"""One folder per worker count (report, stream table, errors, logs of the run and of every single worker)."""
from __future__ import annotations

import dataclasses
import os
import re
import shutil
from typing import Any, Dict, List, Optional

from config import FRAMEWORK_DIR, utc_iso
from insights import request_share_429, requests_per_second, run_insights
from report_generator import (WIDTH, TapSection, _RATE_WORDS, _SAFE_WORDS, _bullet, _fmt, _heading, _row_comment,
                              _same_data, render_table, write_error_csv, write_stream_csv)


def worker_folder(tap_folder: str, workers: int) -> str:
    return os.path.join(tap_folder, "workers_%d" % workers)


def split_worker_logs(log_path: str, worker_ids: List[int]) -> Dict[int, List[str]]:
    """Lines of the run log that belong to each worker (its own events, its HTTP errors, its timeline rows)."""
    patterns = {k: re.compile(r"\[WORKER-%d\]|\bworker=%d\b|\bWorker %d \|" % (k, k, k)) for k in worker_ids}
    result: Dict[int, List[str]] = {k: [] for k in worker_ids}
    with open(log_path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            for k, pattern in patterns.items():
                if pattern.search(line):
                    result[k].append(line)
    return result


def _clock(epoch: Optional[float]) -> str:
    return utc_iso(epoch)[11:19] if epoch else "-"


def _write_logs(folder: str, row: Dict[str, Any], worker_ids: List[int]) -> List[str]:
    """Copy the run log and write one log per worker; returns the relative file names written."""
    log_rel = row.get("log_file")
    log_path = os.path.join(FRAMEWORK_DIR, log_rel) if log_rel else ""
    if not log_path or not os.path.isfile(log_path):
        return []
    logs_dir = os.path.join(folder, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    shutil.copyfile(log_path, os.path.join(logs_dir, "run.log"))
    written = ["logs/run.log"]
    for worker, lines in sorted(split_worker_logs(log_path, worker_ids).items()):
        with open(os.path.join(logs_dir, "worker_%d.log" % worker), "w", encoding="utf-8", newline="") as handle:
            handle.writelines(lines)
        written.append("logs/worker_%d.log" % worker)
    return written


def _worker_activity(stream_results: List[Any]) -> List[List[str]]:
    per_worker: Dict[Any, List[Any]] = {}
    for result in stream_results:
        per_worker.setdefault(result.worker_id, []).append(result)
    rows = []
    for worker, results in sorted(per_worker.items(), key=lambda kv: (kv[0] is None, kv[0])):
        durations = [r.duration for r in results if r.duration is not None]
        starts = [r.start_ts for r in results if r.start_ts]
        ends = [r.end_ts for r in results if r.end_ts]
        rows.append(["-" if worker is None else str(worker), str(len(results)),
                     _fmt(sum(durations), " s", 1) if durations else "-", str(sum(r.records for r in results)),
                     str(sum(1 for r in results if r.status in ("FAILED", "TIMED_OUT"))),
                     _clock(min(starts)) if starts else "-", _clock(max(ends)) if ends else "-"])
    return rows


def _report_lines(section: TapSection, row: Dict[str, Any], base_row: Optional[Dict[str, Any]], stream_results: List[Any],
                  errors: List[Any], recommended: int, run_id: str, log_files: List[str]) -> List[str]:
    workers = int(row["worker_count"])
    width = WIDTH
    effective = row.get("effective_workers")
    lines = ["=" * width, ("WORKER COUNT REPORT: %s with %d worker%s" % (
        section.tap_name, workers, "" if workers == 1 else "s")).center(width), "=" * width, "",
             "Run ID                  : %s" % run_id,
             "Workers requested       : %d" % workers,
             "Streams that ran at once: %s (at most %s)" % (_fmt(row.get("max_observed_concurrency")), _fmt(effective)),
             "Started / finished      : %s / %s" % (row.get("start_time") or "-", row.get("end_time") or "-"), ""]
    lines += _heading("THE RESULT") + _bullet("%s - %s" % (row.get("benchmark_status"), _row_comment(row, recommended)), width, "  ")
    lines.append("")

    share = request_share_429(row)
    lines += _heading("KEY NUMBERS FOR THIS RUN")
    lines += ["  Duration                     : %s" % _fmt(row.get("execution_duration_seconds"), " s", 1),
              "  Faster than 1 worker         : %s" % ("baseline (this is the reference run)" if workers == 1
                                                        else _fmt(row.get("speedup"), "x")),
              "  Time saved vs 1 worker       : %s" % ("-" if workers == 1 else _fmt(row.get("improvement_percentage"), "%", 1)),
              "  Efficiency                   : %s" % ("-" if workers == 1 else _fmt(row.get("parallel_efficiency_percentage"), "%", 1)),
              "  Streams extracted OK         : %s of %s (failed: %s)" % (_fmt(row.get("successful_streams")),
                                                                         _fmt(row.get("total_streams")), _fmt(row.get("failed_streams"))),
              "  Records extracted            : %s (%s per second)" % (_fmt(row.get("total_records")),
                                                                      _fmt(row.get("throughput_records_per_second"), "", 1)),
              "  Same data as 1-worker run    : %s" % _same_data(row),
              "  Rate limited?                : %s" % _RATE_WORDS.get(row.get("rate_limit_encountered"), "-"),
              "  Requests sent                : %s (%s per second)" % (_fmt(row.get("api_request_count")),
                                                                      _fmt(requests_per_second(row), "", 1)),
              "  HTTP 429 responses           : %s (%s of requests)" % (_fmt(row.get("http_429_count")), _fmt(share, "%", 1)),
              "  Throttle signals / retries   : %s / %s" % (_fmt(row.get("throttling_count")), _fmt(row.get("retry_count"))),
              "  Timeouts                     : %s" % _fmt(row.get("timeout_count")),
              "  HTTP 4xx / 5xx responses     : %s / %s" % (_fmt(row.get("http_4xx_count")), _fmt(row.get("http_5xx_count"))),
              "  Safe to use this count?      : %s" % _SAFE_WORDS.get(row.get("worker_count_safe"), "-"), ""]

    lines += _heading("SAFETY CHECKS (against the 1-worker run)")
    verdict = section.decision.verdicts.get(workers) if section.decision else None
    if workers == 1:
        lines += ["  This is the reference run, so it has nothing to be checked against.", ""]
    elif verdict is None:
        lines += ["  No safety verdict was computed for this worker count.", ""]
    else:
        lines += render_table(["Check", "Result", "Detail"], [[c.name, "PASS" if c.passed else "FAIL", c.detail]
                                                             for c in verdict.checks], "  ")
        for warning in verdict.warnings:
            lines += _bullet("Note: " + warning, width)
        lines.append("")

    lines += _heading("ACTIVITY OF EACH WORKER")
    lines += render_table(["Worker", "Streams run", "Busy time", "Records", "Failed", "First start", "Last end"],
                          _worker_activity(stream_results), "  ") + [""]

    lines += _heading("STREAMS")
    stream_rows = [[r.stream_name[:48], "-" if r.worker_id is None else r.worker_id, _clock(r.start_ts),
                    _fmt(r.duration, " s", 1), r.records, r.status, _fmt(r.http_429), _fmt(r.retries),
                    (r.error_category or "-")] for r in stream_results]
    lines += render_table(["Stream", "Worker", "Start (UTC)", "Duration", "Records", "Status", "429", "Retries", "Error"],
                          stream_rows, "  ") + [""]

    lines += _heading("PROBLEMS")
    if errors:
        counts: Dict[str, int] = {}
        for error in errors:
            counts[error.category] = counts.get(error.category, 0) + 1
        lines.append("  Events by category: " + ", ".join("%s=%d" % kv for kv in sorted(counts.items())))
        for error in errors[:10]:
            lines += _bullet("worker %s, %s: %s%s - %s" % (
                error.worker_id if error.worker_id is not None else "-", error.stream_name or "-", error.category,
                (" " + str(error.http_status)) if error.http_status else "", error.message[:160]), width)
        if len(errors) > 10:
            lines.append("  ... %d more in errors.csv" % (len(errors) - 10))
    else:
        lines.append("  None: no failed streams, no HTTP errors, no rate limiting.")
    lines.append("")

    lines += _heading("INSIGHTS FOR THIS RUN")
    for sentence in run_insights(row, stream_results, base_row):
        lines += _bullet(sentence, width)
    for note in [n for n in (row.get("notes") or "").split(" | ") if n]:
        lines += _bullet("Note: " + note, width)
    lines.append("")

    lines += _heading("FILES OF THIS WORKER COUNT")
    lines += ["  report.txt     this report", "  streams.csv    one row per stream", "  errors.csv     HTTP errors and failed streams"]
    if log_files:
        lines.append("  logs/run.log   complete log of this run (scheduler, every worker, timeline, concurrency)")
        lines += ["  %-14s events of worker %s only" % (name, name[len("logs/worker_"):-len(".log")]) for name in log_files[1:]]
    else:
        lines.append("  (no run log was found)")
    lines += ["=" * width, ""]
    return lines


def write_worker_count_reports(tap_folder: str, section: TapSection, run_id: str) -> List[str]:
    """Write ``workers_<N>/`` for every worker count that ran; returns the folders written."""
    if section.skipped or section.decision is None:
        return []
    rows = [r for r in section.rows if r.get("execution_mode") == "stream_pool" and r.get("worker_count") not in ("", None)]
    base_row = next((r for r in rows if int(r["worker_count"]) == 1), None)
    written = []
    for row in rows:
        workers = int(row["worker_count"])
        folder = worker_folder(tap_folder, workers)
        os.makedirs(folder, exist_ok=True)
        stream_results = [s for s in section.stream_results if s.worker_count == workers]
        errors = [e for e in section.errors if e.worker_count == workers]
        subset = dataclasses.replace(section, stream_results=stream_results, errors=errors)
        write_stream_csv(os.path.join(folder, "streams.csv"), [subset])
        write_error_csv(os.path.join(folder, "errors.csv"), [subset])
        worker_ids = sorted({s.worker_id for s in stream_results if s.worker_id is not None})
        log_files = _write_logs(folder, row, worker_ids)
        lines = _report_lines(section, row, base_row, stream_results, errors, section.decision.recommended_workers,
                              run_id, log_files)
        with open(os.path.join(folder, "report.txt"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines))
        written.append(folder)
    return written
