"""Session-wide reports: every execution of a benchmark session (scope x iteration x worker count) in one place.

* ``consolidated_report.csv``          one row per execution and worker count (same columns as every tap CSV,
                                       so the column dictionary ``parallelism_report_columns.txt`` applies)
* ``consolidated_stream_results.csv``  one row per stream, worker count and execution
* ``consolidated_errors.csv``          every HTTP error, throttle event and failed stream of every execution
* ``consolidated_report.txt``          comparison of worker counts, full catalog vs single streams, per-stream
                                       ranking, failures, errors, rate limiting and run-to-run variation

Everything is derived from the sections the framework already built; nothing is measured again here.
"""
from __future__ import annotations

import csv
import os
import statistics
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from insights import pool_rows
from management_report import CSV_COLUMN_NAMES, csv_rows
from report_generator import (WIDTH, TapSection, _bullet, _fmt, _heading, _wrap, render_table, write_error_csv,
                              write_stream_csv)
from scopes import FULL_CATALOG, STREAM_BY_STREAM

CONSOLIDATED_TXT = "consolidated_report.txt"
CONSOLIDATED_CSV = "consolidated_report.csv"
CONSOLIDATED_STREAMS_CSV = "consolidated_stream_results.csv"
CONSOLIDATED_ERRORS_CSV = "consolidated_errors.csv"
_RANK = {"SUCCESS": 0, "PARTIAL": 1, "FAILURE": 2, "SKIPPED": 3}
_STATUS = {"SUCCESS": "Success", "PARTIAL": "Partial", "FAILURE": "Failed", "SKIPPED": "Not run"}
_MODE_TEXT = {FULL_CATALOG: "full catalog (all selected streams together)",
              STREAM_BY_STREAM: "stream by stream (each stream alone)"}


# ----------------------------------------------------------------------------- small helpers

def _num(value: Any) -> Optional[float]:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _sum(values: Sequence[Any]) -> Optional[float]:
    numbers = [v for v in values if _num(v) is not None]
    return sum(numbers) if numbers else None


def _median(values: Sequence[Any]) -> Optional[float]:
    numbers = [v for v in values if _num(v) is not None]
    return statistics.median(numbers) if numbers else None


def _worst(statuses: Sequence[str]) -> str:
    return max(statuses, key=lambda s: _RANK.get(s, 2)) if statuses else "SKIPPED"


def _cnt(value: Any) -> str:
    """A count for a table: whole numbers without decimals, 'n/a' when not measured."""
    number = _num(value)
    if number is None:
        return "n/a"
    return str(int(round(number))) if abs(number - round(number)) < 1e-9 else "%.1f" % number


def _workers(workers: Any) -> int:
    return int(workers)


def _workers_text(workers: int) -> str:
    return "%d worker%s" % (workers, "" if workers == 1 else "s")


# ----------------------------------------------------------------------------- aggregation

def _aggregate(rows_by_iteration: Dict[int, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Combine the rows of one (tap, mode, worker count): per iteration the executions are added up (a stream-by-stream
    session adds up all its streams), then the iterations are reduced to a median (time, records) or a total (events)."""
    per_iteration = []
    for iteration in sorted(rows_by_iteration):
        rows = rows_by_iteration[iteration]
        per_iteration.append({
            "iteration": iteration,
            "duration": _sum([r.get("execution_duration_seconds") for r in rows]),
            "records": _sum([r.get("total_records") for r in rows]),
            "requests": _sum([r.get("api_request_count") for r in rows]),
            "http_429": _sum([r.get("http_429_count") for r in rows]),
            "throttling": _sum([r.get("throttling_count") for r in rows]),
            "retries": _sum([r.get("retry_count") for r in rows]),
            "errors": _sum([(r.get("api_failed_request_count") or 0) + (r.get("extraction_error_count") or 0)
                            if r.get("api_failed_request_count") is not None else r.get("extraction_error_count")
                            for r in rows]),
            "failed_streams": _sum([r.get("failed_streams") for r in rows]),
            "status": _worst([r.get("extraction_status") or "FAILURE" for r in rows]),
            "executions": len(rows)})
    duration = _median([p["duration"] for p in per_iteration])
    records = _median([p["records"] for p in per_iteration])
    return {"per_iteration": per_iteration, "duration": duration, "records": records,
            "rate": (records / duration) if records is not None and duration else None,
            "requests": _sum([p["requests"] for p in per_iteration]),
            "http_429": _sum([p["http_429"] for p in per_iteration]),
            "throttling": _sum([p["throttling"] for p in per_iteration]),
            "retries": _sum([p["retries"] for p in per_iteration]),
            "errors": _sum([p["errors"] for p in per_iteration]),
            "failed_streams": _sum([p["failed_streams"] for p in per_iteration]),
            "status": _worst([p["status"] for p in per_iteration]),
            "executions": sum(p["executions"] for p in per_iteration)}


def _groups(sections: Sequence[TapSection]) -> Dict[Tuple[str, str], Dict[int, Dict[str, Any]]]:
    """{(tap, mode): {worker count: aggregate}} over every execution that produced worker-count rows."""
    raw: Dict[Tuple[str, str], Dict[int, Dict[int, List[Dict[str, Any]]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list)))
    for section in sections:
        if section.skipped:
            continue
        for row in pool_rows(section):
            raw[(section.tap_name, section.scope.mode)][_workers(row["worker_count"])][section.scope.iteration].append(row)
    return {key: {w: _aggregate(by_iter) for w, by_iter in sorted(by_worker.items())} for key, by_worker in raw.items()}


def _speedup(group: Dict[int, Dict[str, Any]], workers: int) -> Optional[float]:
    base, current = group.get(1), group.get(workers)
    if not base or not current or not base["duration"] or not current["duration"]:
        return None
    if base["status"] != "SUCCESS" or current["status"] != "SUCCESS":
        return None       # not like-for-like when a run failed streams
    return base["duration"] / current["duration"]


# ----------------------------------------------------------------------------- CSV outputs

def write_consolidated_csv(path: str, sections: Sequence[TapSection]) -> int:
    """One row per execution and worker count; file paths are relative to the run folder."""
    count = 0
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMN_NAMES, lineterminator="\n")
        writer.writeheader()
        for section in sections:
            for row in csv_rows(section, section.has_logs, section.has_output):
                for key in ("log_file", "output_file"):
                    if row.get(key):
                        row[key] = "%s/%s" % (row["results_folder"], row[key])
                writer.writerow(row)
                count += 1
    return count


# ----------------------------------------------------------------------------- TXT sections

def _execution_rows(sections: Sequence[TapSection]) -> List[List[str]]:
    table = []
    for section in sections:
        rows = pool_rows(section) if not section.skipped else []
        if not rows:
            table.append([section.rel_folder, section.scope.mode, section.scope.name, section.scope.iteration, "-", "-",
                          "-", "-", "Not run: " + (section.skip_reasons[0][:60] if section.skip_reasons else "see report")])
            continue
        success = [r for r in rows if r.get("extraction_status") == "SUCCESS"]
        fastest = min(success, key=lambda r: r["execution_duration_seconds"]) if success else None
        base = next((r for r in rows if _workers(r["worker_count"]) == 1), None)
        recommended = section.decision.recommended_workers if section.decision else 0
        single = section.scope.mode == STREAM_BY_STREAM
        if single:          # one work unit: the fastest worker count is just noise, show the 1-worker time of the stream
            time_text = "%s at 1 worker" % _fmt((base or {}).get("execution_duration_seconds"), " s", 1)
        elif fastest:
            time_text = "%s, %s" % (_workers_text(_workers(fastest["worker_count"])),
                                    _fmt(fastest["execution_duration_seconds"], " s", 1))
        else:
            time_text = "-"
        table.append([
            section.rel_folder, section.scope.mode, section.scope.name, section.scope.iteration,
            ",".join(str(_workers(r["worker_count"])) for r in rows),
            "n/a (1 unit)" if single else (recommended if recommended else "1 (no safe gain)"), time_text,
            _cnt(base.get("total_records")) if base else "-",
            "%d/%d runs OK (%s)" % (len(success), len(rows), _STATUS[_worst([r.get("extraction_status") or "FAILURE"
                                                                              for r in rows])])])
    return table


def _comparison_tables(groups: Dict[Tuple[str, str], Dict[int, Dict[str, Any]]], iterations: int) -> List[str]:
    lines: List[str] = []
    for (tap, mode), group in sorted(groups.items()):
        lines.append("%s - %s" % (tap, _MODE_TEXT.get(mode, mode)))
        table = []
        for workers, agg in group.items():
            speed = _speedup(group, workers)
            if mode == STREAM_BY_STREAM:
                speed_text = "baseline" if workers == 1 else "n/a (1 unit)"
            else:
                speed_text = "baseline" if workers == 1 else _fmt(speed, "x")
            table.append([workers, _fmt(agg["duration"], " s", 1), _cnt(agg["records"]), _fmt(agg["rate"], "", 1),
                          speed_text, _cnt(agg["http_429"]), _cnt(agg["throttling"]),
                          _cnt(agg["retries"]), _cnt(agg["errors"]), _cnt(agg["failed_streams"]),
                          _STATUS.get(agg["status"], agg["status"])])
        lines += render_table(["Workers", "Time", "Records", "Records/s", "Speed-up", "HTTP 429", "Throttling", "Retries",
                               "Errors", "Failed streams", "Status"], table, "  ")
        if mode == STREAM_BY_STREAM:
            lines += _bullet("No speed-up is computed here: every stream is one work unit and cannot use more than one "
                             "worker, so a time difference between worker counts is run-to-run variation (for example "
                             "warm-up of the first run), not an effect of parallelism.", WIDTH)
        lines.append("")
    note = ["Time and records are medians over the iterations; HTTP 429, throttling, retries, errors and failed streams "
            "are totals over all iterations (n/a = not measurable). In stream-by-stream mode the time is the SUM of all "
            "streams, each run on its own."]
    if iterations > 1:
        note[0] += " %d iterations per execution." % iterations
    return lines + _wrap(note[0], WIDTH, "  ") + [""]


def _full_vs_streams(groups: Dict[Tuple[str, str], Dict[int, Dict[str, Any]]]) -> List[str]:
    lines: List[str] = []
    for tap in sorted({tap for tap, _mode in groups}):
        full, single = groups.get((tap, FULL_CATALOG)), groups.get((tap, STREAM_BY_STREAM))
        if not full or not single:
            continue
        table = []
        reference = single.get(1, {}).get("duration")       # all streams one after another with 1 worker = sequential cost
        for workers in sorted(set(full) & set(single)):
            a, b = full[workers]["duration"], single[workers]["duration"]
            gain = (reference - a) / reference * 100.0 if a is not None and reference else None
            table.append([workers, _fmt(a, " s", 1), _fmt(b, " s", 1), _fmt(gain, "%", 1),
                          _cnt(full[workers]["records"]), _cnt(single[workers]["records"])])
        lines += ["%s" % tap] + render_table(
            ["Workers", "Full catalog (together)", "Streams one by one (sum)", "Time saved vs sequential (streams @1 worker)",
             "Records (full)", "Records (streams)"], table, "  ")
        lines += _bullet("Sequential reference = the sum of all single-stream times at 1 worker (%s). The full-catalog time at "
                         "N workers shows how much of it running the streams together saves. A record difference means the "
                         "data changed between the executions or a stream failed." % _fmt(reference, " s", 1), WIDTH) + [""]
    return lines


def _stream_tables(sections: Sequence[TapSection]) -> List[str]:
    """Per-stream time by worker count: alone (stream-by-stream) and inside the full-catalog runs."""
    lines: List[str] = []
    for tap in sorted({s.tap_name for s in sections}):
        for mode, title in ((STREAM_BY_STREAM, "alone (one stream per execution; the time of a stream and its children)"),
                            (FULL_CATALOG, "inside the full-catalog executions (streams overlap, times are not additive)")):
            cells: Dict[str, Dict[int, List[float]]] = defaultdict(lambda: defaultdict(list))
            records: Dict[str, Dict[int, int]] = defaultdict(dict)
            members: Dict[str, List[str]] = defaultdict(list)
            status: Dict[str, List[str]] = defaultdict(list)
            worker_counts = set()
            for section in sections:
                if section.tap_name != tap or section.scope.mode != mode or section.skipped:
                    continue
                for result in section.stream_results:
                    # Streams of one work unit share the time of the unit (a parent and its children are extracted by one
                    # process), so they are shown as ONE row; only streams timed separately (batches) get a row each.
                    key = result.stream_name if result.timing_basis == "schema_markers" else result.unit_id
                    if result.stream_name not in members[key]:
                        members[key].append(result.stream_name)
                    if result.duration is not None:
                        cells[key][result.worker_count].append(result.duration)
                        worker_counts.add(result.worker_count)
                    if result.worker_count == 1:
                        records[key][section.scope.iteration] = records[key].get(section.scope.iteration, 0) + result.records
                    status[key].append("SUCCESS" if result.status in ("COMPLETED", "COMPLETED_WITH_LIMIT") else "FAILURE")
            if not cells:
                continue
            columns = sorted(worker_counts)
            ranked = sorted(cells, key=lambda s: -(_median(cells[s].get(columns[0], [])) or 0.0))
            total_first = _sum([_median(cells[s].get(columns[0], [])) for s in cells]) or 0.0
            table = []
            for key in ranked:
                first = _median(cells[key].get(columns[0], []))
                names = members[key]
                label = names[0] if len(names) == 1 else "%s (+ %s)" % (names[0], ", ".join(names[1:]))
                table.append([label[:48], _cnt(_median(list(records[key].values()))) if records[key] else "n/a"] +
                             [_fmt(_median(cells[key].get(w, [])), " s", 1) for w in columns] +
                             [_fmt(first / total_first * 100.0, "%", 0) if first is not None and total_first else "n/a",
                              _STATUS[_worst(status[key])]])
            lines += ["%s - streams %s" % (tap, title)]
            lines += render_table(["Stream (+ child streams)", "Records"] + ["%d w" % w for w in columns] +
                                  ["Share @%dw" % columns[0], "Status"], table, "  ")
            lines += ["  (slowest first; one row per work unit: a stream and its child streams are extracted together and "
                      "share the time; medians over iterations; 'w' = workers)", ""]
    return lines


def _failure_lines(sections: Sequence[TapSection]) -> List[str]:
    bad = []
    for section in sections:
        if section.skipped:
            bad.append([section.rel_folder, "-", "Not run", "; ".join(section.skip_reasons)[:90]])
            continue
        for row in pool_rows(section):
            if row.get("extraction_status") != "SUCCESS":
                bad.append([section.rel_folder, _workers(row["worker_count"]), _STATUS.get(row.get("extraction_status"), "Failed"),
                            ((row.get("failed_stream_names") or "") + " " + (row.get("error_summary") or "")).strip()[:90]])
    if not bad:
        return ["  Every execution and every worker count completed successfully (no failed or partial run)."]
    return render_table(["Execution folder", "Workers", "Status", "Failed streams / reason"], bad, "  ")


def _error_lines(sections: Sequence[TapSection]) -> List[str]:
    patterns: Dict[Tuple[str, Any, str], Dict[str, Any]] = {}
    for section in sections:
        for error in section.errors:
            key = (error.category, error.http_status, error.message.replace("\n", " ")[:70])
            entry = patterns.setdefault(key, {"count": 0, "folders": set(), "recovered": True})
            entry["count"] += 1
            entry["folders"].add(section.rel_folder)
            entry["recovered"] = entry["recovered"] and bool(error.stream_eventually_succeeded)
    if not patterns:
        return ["  No HTTP error, throttle event or failed stream was recorded in any execution."]
    table = [[cat, status if status else "-", entry["count"], len(entry["folders"]),
              "yes" if entry["recovered"] else "NO", message]
             for (cat, status, message), entry in sorted(patterns.items(), key=lambda kv: -kv[1]["count"])[:12]]
    lines = render_table(["Category", "HTTP", "Events", "Executions", "Recovered?", "Example message"], table, "  ")
    lines += ["  (most frequent first; every single event with its URL, stream and worker: consolidated_errors.csv)"]
    return lines


def _impact_lines(sections: Sequence[TapSection], groups: Dict[Tuple[str, str], Dict[int, Dict[str, Any]]]) -> List[str]:
    rows = [(s, r) for s in sections if not s.skipped for r in pool_rows(s)]
    limited = [(s, r) for s, r in rows if r.get("rate_limit_encountered") == "YES"]
    unknown = [(s, r) for s, r in rows if r.get("rate_limit_encountered") == "UNKNOWN"]
    lines: List[str] = []
    if limited:
        first = min(limited, key=lambda sr: _workers(sr[1]["worker_count"]))
        lines += _bullet("Rate limiting / throttling WAS observed in %d of %d runs; lowest worker count affected: %d (%s: %s "
                         "HTTP 429, %s throttle signals, %s retries)." % (
                             len(limited), len(rows), _workers(first[1]["worker_count"]), first[0].rel_folder,
                             _fmt(first[1].get("http_429_count")), _fmt(first[1].get("throttling_count")),
                             _fmt(first[1].get("retry_count"))), WIDTH)
    elif unknown:
        lines += _bullet("Rate limiting could not be measured for some runs (HTTP traffic not instrumented); it cannot be "
                         "ruled out.", WIDTH)
    else:
        lines += _bullet("No HTTP 429, Retry-After or quota signal in any of the %d runs: no rate limiting or throttling "
                         "was observed at any tested worker count." % len(rows), WIDTH)
    for (tap, mode), group in sorted(groups.items()):
        rates = [(w, agg["requests"] / agg["duration"] / max(1, len(agg["per_iteration"])))
                 for w, agg in group.items() if agg["requests"] and agg["duration"]]
        if len(rates) > 1:
            lines += _bullet("%s (%s): API request rate %s." % (tap, mode, ", ".join(
                "%.1f req/s at %d worker(s)" % (rate, w) for w, rate in rates)), WIDTH)
    return lines


def _variability_lines(groups: Dict[Tuple[str, str], Dict[int, Dict[str, Any]]]) -> List[str]:
    table = []
    for (tap, mode), group in sorted(groups.items()):
        for workers, agg in group.items():
            values = [p["duration"] for p in agg["per_iteration"] if p["duration"] is not None]
            if len(values) < 2:
                continue
            median = statistics.median(values)
            table.append([tap, mode, workers, len(values), _fmt(min(values), " s", 1), _fmt(median, " s", 1),
                          _fmt(max(values), " s", 1), _fmt((max(values) - min(values)) / median * 100.0 if median else None, "%", 0)])
    if not table:
        return []
    return render_table(["Tap", "Mode", "Workers", "Iterations", "Fastest", "Median", "Slowest", "Spread"], table, "  ") + [
        "  Spread = (slowest - fastest) / median. A large spread means API/network variation is bigger than the differences "
        "between worker counts.", ""]


def _summary_bullets(sections: Sequence[TapSection], groups: Dict[Tuple[str, str], Dict[int, Dict[str, Any]]]) -> List[str]:
    done = [s for s in sections if not s.skipped and pool_rows(s)]
    rows = [r for s in done for r in pool_rows(s)]
    ok = sum(1 for r in rows if r.get("extraction_status") == "SUCCESS")
    out = ["%d execution(s) -> %d worker-count run(s): %d succeeded, %d partial, %d failed%s." % (
        len(sections), len(rows), ok, sum(1 for r in rows if r.get("extraction_status") == "PARTIAL"),
        sum(1 for r in rows if r.get("extraction_status") == "FAILURE"),
        "; %d execution(s) not run" % (len(sections) - len(done)) if len(sections) != len(done) else "")]
    for (tap, mode), group in sorted(groups.items()):
        good = {w: a for w, a in group.items() if a["status"] == "SUCCESS" and a["duration"]}
        if not good:
            out.append("%s (%s): no worker count completed successfully." % (tap, mode))
            continue
        best = min(good, key=lambda w: good[w]["duration"])
        speed = _speedup(group, best)
        if mode == FULL_CATALOG:
            recs = Counter(s.decision.recommended_workers for s in done
                           if s.tap_name == tap and s.scope.mode == mode and s.decision)
            out.append("%s, full catalog: fastest at %d workers (%s%s); recommended worker count by the safety analysis: %s." % (
                tap, best, _fmt(good[best]["duration"], " s", 1), ", %.2fx faster than 1 worker" % speed if speed and best > 1 else "",
                ", ".join("%s (in %d execution(s))" % (w or "1", n) for w, n in sorted(recs.items())) or "n/a"))
        else:
            out.append("%s, stream by stream: all streams one after another take %s at 1 worker. Worker counts do not change "
                       "the work of a single stream (%s at %d workers is run-to-run variation, not a speed-up)." % (
                           tap, _fmt(good.get(1, {}).get("duration"), " s", 1), _fmt(good[best]["duration"], " s", 1), best))
    return out


def write_consolidated_txt(path: str, sections: Sequence[TapSection], meta: Dict[str, Any]) -> None:
    groups = _groups(sections)
    iterations = int(meta.get("iterations") or 1)
    lines: List[str] = ["=" * WIDTH, "CONSOLIDATED BENCHMARK REPORT - ALL EXECUTIONS OF THIS SESSION".center(WIDTH), "=" * WIDTH, "",
                        "Run ID               : %s" % meta.get("run_id"),
                        "Started / finished   : %s / %s" % (meta.get("started"), meta.get("finished")),
                        "Taps                 : %s" % ", ".join(sorted({s.tap_name for s in sections})),
                        "Execution mode       : %s" % meta.get("execution_mode"),
                        "Iterations           : %s" % iterations,
                        "Worker counts tested : %s" % ", ".join(map(str, meta.get("workers", []))),
                        "Executions           : %d (one folder each; see section 2)" % len(sections), ""]
    lines += _heading("1. SUMMARY")
    for text in _summary_bullets(sections, groups):
        lines += _bullet(text, WIDTH)
    if meta.get("interrupted"):
        lines += _bullet("The session was INTERRUPTED: executions after the interruption are missing.", WIDTH)
    lines += [""]
    lines += _heading("2. EXECUTIONS (each has its own folder with report, CSV, errors and logs)")
    lines += render_table(["Folder (below the run folder)", "Mode", "Scope", "Iter", "Workers", "Recommended", "Fastest / time",
                           "Records", "Result"], _execution_rows(sections)) + [""]
    lines += _heading("3. COMPARISON BY WORKER COUNT")
    lines += _comparison_tables(groups, iterations) if groups else ["  No worker-count run produced results.", ""]
    both = _full_vs_streams(groups)
    lines += _heading("4. FULL CATALOG VS INDIVIDUAL STREAMS")
    lines += both if both else ["  Not applicable: this session did not run both a full-catalog and a stream-by-stream execution "
                                "(set execution_mode to \"both\" to get this comparison).", ""]
    lines += _heading("5. INDIVIDUAL STREAM PERFORMANCE")
    stream_lines = _stream_tables(sections)
    lines += stream_lines if stream_lines else ["  No stream-level results.", ""]
    lines += _heading("6. SUCCESS AND FAILURE") + _failure_lines(sections) + [""]
    lines += _heading("7. ERRORS AND FAILURES (all executions)") + _error_lines(sections) + [""]
    lines += _heading("8. PARALLELISM IMPACT: RATE LIMITING AND THROTTLING") + _impact_lines(sections, groups) + [""]
    variability = _variability_lines(groups)
    lines += _heading("9. RUN-TO-RUN VARIATION (iterations)")
    lines += variability if variability else ["  Not applicable: every execution ran once (set iterations to 2 or more to "
                                              "measure run-to-run variation).", ""]
    lines += _heading("FILES")
    lines += ["  consolidated_report.txt / .csv     this report and one row per execution and worker count",
              "  consolidated_stream_results.csv    one row per stream, worker count and execution",
              "  consolidated_errors.csv            every error / throttle event / failed stream of every execution",
              "  parallelism_report.txt / .csv      the overview of the session (one entry per execution)",
              "  parallelism_report_columns.txt     (inside each execution folder) meaning of every CSV column",
              "  <execution folder>/                parallelism_report.txt/.csv, logs_<tap>/workers_<N>.log, errors.csv,",
              "                                     stream_level_results.csv, workers_<N>/ (report + one log per worker)",
              "  logs/<tap>/%s/                      the original run logs of every execution" % meta.get("run_id"),
              "  Timings come from one run per worker count and iteration and vary with API load.", "=" * WIDTH, ""]
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))


def write_consolidated_reports(run_dir: str, sections: Sequence[TapSection], meta: Dict[str, Any]) -> None:
    """Write the four consolidated files into the run folder."""
    write_consolidated_csv(os.path.join(run_dir, CONSOLIDATED_CSV), sections)
    write_stream_csv(os.path.join(run_dir, CONSOLIDATED_STREAMS_CSV), sections)
    write_error_csv(os.path.join(run_dir, CONSOLIDATED_ERRORS_CSV), sections)
    write_consolidated_txt(os.path.join(run_dir, CONSOLIDATED_TXT), sections, meta)


def console_summary(sections: Sequence[TapSection], run_dir: str) -> List[str]:
    """Compact terminal summary of a multi-execution session."""
    lines = ["", "=" * 70, "BENCHMARK SESSION SUMMARY: %d execution(s)" % len(sections), "=" * 70]
    for section in sections:
        rows = pool_rows(section) if not section.skipped else []
        if not rows:
            lines.append("  %-52s not run" % section.rel_folder[:52])
            continue
        success = [r for r in rows if r.get("extraction_status") == "SUCCESS"]
        fastest = min(success, key=lambda r: r["execution_duration_seconds"]) if success else None
        lines.append("  %-52s %d/%d runs OK  fastest %s  recommended %s" % (
            section.rel_folder[:52], len(success), len(rows),
            "%d w, %s" % (_workers(fastest["worker_count"]), _fmt(fastest["execution_duration_seconds"], " s", 1))
            if fastest else "-", (section.decision.recommended_workers or 1) if section.decision else "-"))
    lines += ["Consolidated report  : %s" % os.path.join(run_dir, CONSOLIDATED_TXT),
              "Consolidated CSV     : %s" % os.path.join(run_dir, CONSOLIDATED_CSV),
              "Every execution has its own folder under: %s" % run_dir, "=" * 70]
    return lines
