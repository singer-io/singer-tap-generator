"""CSV, TXT and JSON report generation (deterministic: same input => same output)."""
from __future__ import annotations

import csv
import json
import textwrap
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from config import utc_iso
from decision import Decision
from scopes import ExecutionScope
from insights import (pool_rows as _pool_rows, recommendation_lines, request_share_429, requests_per_second,
                      tap_insights)

CSV_COLUMNS = [
    # --- primary columns (the answer, at a glance)
    "tap_name",
    "can_parallel_extraction_be_done",             # YES/NO: parallel extraction technically worked (tap level)
    "max_workers_successfully_tested",             # highest worker count whose run passed every check (tap level)
    "max_recommended_workers_without_rate_limit",  # highest worker count with no rate-limit signal up to it (tap level)
    "worker_count",                                # workers used in THIS run (row level)
    "rate_limit_encountered",                      # YES/NO/UNKNOWN in THIS run
    "extraction_status",                           # SUCCESS / PARTIAL / FAILURE / SKIPPED in THIS run
    "total_records",
    "execution_duration_seconds",                  # execution time of THIS run
    # --- decision detail
    "recommended_worker_count", "evaluation_status", "benchmark_status", "worker_count_safe",
    "speedup", "improvement_percentage", "sequential_duration_seconds", "throughput_records_per_second",
    # --- volume and concurrency
    "total_streams", "successful_streams", "failed_streams", "limited_streams", "record_limit",
    "max_observed_concurrency", "effective_workers",
    "http_429_count", "throttling_count", "rate_limit_signals", "retry_count", "http_4xx_count", "http_5xx_count",
    "timeout_count", "extraction_error_count", "failed_stream_names", "error_summary", "start_time", "end_time",
    # --- additional columns
    "decision_scope", "decision_basis", "decision_summary", "worker_safety_notes", "execution_mode", "run_id",
    "rate_limit_info", "skipped_streams", "attempted_streams", "not_attempted_streams", "success_rate_percentage",
    "limited_stream_names", "scheduling_units", "avg_observed_concurrency", "concurrency_verdict",
    "total_stream_execution_seconds", "parallel_efficiency_percentage", "api_request_count",
    "api_requests_after_limit", "network_error_count", "throttle_log_mentions", "http_status_counts",
    "detected_rate_limit_headers", "rate_limit_near_count", "rate_limit_min_remaining", "records_match_baseline",
    "longest_unit_seconds", "longest_unit_name", "avg_process_startup_seconds", "skipped_stream_names", "notes",
    "log_file", "output_file", "selection_mode", "scope", "iteration", "results_folder",
]

STREAM_COLUMNS = ["tap_name", "stream_name", "worker_count", "worker_id", "start_time", "end_time",
                  "duration_seconds", "records_extracted", "record_limit", "stream_status", "http_429_count",
                  "retry_count", "throttling_count", "error_category", "error_message", "overlapped_with_other_stream",
                  "work_unit", "metrics_scope", "timing_basis", "api_requests_after_limit",
                  "selection_mode", "scope", "iteration", "results_folder"]

ERROR_COLUMNS = ["tap_name", "stream_name", "worker_id", "worker_count", "timestamp", "category", "http_status",
                 "message", "retry_count", "stream_eventually_succeeded", "source", "url",
                 "selection_mode", "scope", "iteration", "results_folder"]

DECISION_SCOPE = "TAP_LEVEL (can_parallel, max_workers_*, recommended, evaluation_status): same value on every row of " \
                 "this tap, derived from all worker counts; worker_count, rate_limit_encountered, extraction_status and " \
                 "worker_count_safe are per row"


@dataclass
class TapSection:
    tap_name: str
    status: str = "EVALUATED"                    # EVALUATED | SKIPPED | SKIPPED_INVALID_CONFIG | SKIPPED_ENVIRONMENT
    skip_reasons: List[str] = field(default_factory=list)
    rows: List[Dict[str, Any]] = field(default_factory=list)
    selected_streams: int = 0
    excluded_streams: int = 0
    excluded_names: List[str] = field(default_factory=list)
    record_limit_text: str = "unlimited"
    notes: List[str] = field(default_factory=list)
    stream_outcomes: Dict[int, Dict[str, str]] = field(default_factory=dict)
    stream_results: List[Any] = field(default_factory=list)
    errors: List[Any] = field(default_factory=list)
    decision: Optional[Decision] = None
    rate_limit_info: str = "UNKNOWN"
    scope: ExecutionScope = field(default_factory=ExecutionScope)
    custom_streams: List[str] = field(default_factory=list)      # explicit stream list this execution was limited to
    has_logs: bool = False                                       # logs_<tap>/ was written (set by the report writer)
    has_output: bool = False                                     # output_<tap>/ was written (set by the report writer)

    def scope_fields(self) -> Dict[str, Any]:
        return {"selection_mode": self.scope.mode, "scope": self.scope.name, "iteration": self.scope.iteration,
                "results_folder": self.rel_folder}

    @property
    def skipped(self) -> bool:
        return self.status.startswith("SKIPPED")

    @property
    def rel_folder(self) -> str:
        """Folder of this execution below the run folder (plain ``<tap>`` for the default scope)."""
        return self.scope.folder(self.tap_name)

    @property
    def label(self) -> str:
        """Unique, human-readable name of this execution (the tap name for the default scope)."""
        return self.scope.label(self.tap_name)

    def stamp_rows(self) -> None:
        """Tell every row which execution it belongs to (columns selection_mode, scope, iteration, results_folder)."""
        for row in self.rows:
            for key, value in self.scope_fields().items():
                row.setdefault(key, value)


def skipped_row(tap_name: str, status: str, reasons: Sequence[str], run_id: str, rate_limit: str = "UNKNOWN") -> Dict[str, Any]:
    now = utc_iso()
    return {"tap_name": tap_name, "benchmark_status": status, "can_parallel_extraction_be_done": "NO",
            "max_workers_successfully_tested": 0, "max_recommended_workers_without_rate_limit": 0,
            "recommended_worker_count": 0, "evaluation_status": "NOT_EVALUATED", "rate_limit_encountered": "N/A",
            "extraction_status": "SKIPPED", "decision_scope": DECISION_SCOPE, "decision_basis": "NOT_EVALUATED_SKIPPED",
            "decision_summary": "not benchmarked: " + "; ".join(reasons), "rate_limit_info": rate_limit,
            "error_summary": "; ".join(reasons), "start_time": now, "end_time": now, "execution_mode": "none",
            "run_id": run_id, "notes": "not executed"}


def _csv_value(value: Any) -> Any:
    return "" if value is None else value


def write_csv(path: str, sections: Sequence[TapSection]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for section in sections:
            for row in section.rows:
                writer.writerow({k: _csv_value(row.get(k)) for k in CSV_COLUMNS})


def write_stream_csv(path: str, sections: Sequence[TapSection]) -> int:
    count = 0
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=STREAM_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for section in sections:
            for r in section.stream_results:
                writer.writerow({
                    "tap_name": r.tap_name, "stream_name": r.stream_name, "worker_count": r.worker_count,
                    "worker_id": _csv_value(r.worker_id),
                    "start_time": utc_iso(r.start_ts) if r.start_ts else "", "end_time": utc_iso(r.end_ts) if r.end_ts else "",
                    "duration_seconds": round(r.duration, 3) if r.duration is not None else "",
                    "records_extracted": r.records, "record_limit": _csv_value(r.record_limit) if r.record_limit else "unlimited",
                    "stream_status": r.status, "http_429_count": _csv_value(r.http_429), "retry_count": _csv_value(r.retries),
                    "throttling_count": _csv_value(r.throttling), "error_category": r.error_category,
                    "error_message": r.error_message, "overlapped_with_other_stream": r.overlapped,
                    "work_unit": r.unit_id, "metrics_scope": r.metrics_scope, "timing_basis": r.timing_basis,
                    "api_requests_after_limit": r.api_requests_after_limit, **section.scope_fields()})
                count += 1
    return count


def write_error_csv(path: str, sections: Sequence[TapSection]) -> int:
    count = 0
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ERROR_COLUMNS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        for section in sections:
            for error in section.errors:
                writer.writerow({**{k: _csv_value(v) for k, v in error.as_dict().items()}, **section.scope_fields()})
                count += 1
    return count


def write_summary_json(path: str, meta: Dict[str, Any], sections: Sequence[TapSection]) -> None:
    taps = []
    for section in sections:
        taps.append({
            "tap_name": section.tap_name, "execution": section.label, "selection_mode": section.scope.mode,
            "scope": section.scope.name, "iteration": section.scope.iteration, "results_folder": section.rel_folder,
            "explicit_streams": section.custom_streams,
            "status": section.status, "skip_reasons": section.skip_reasons,
            "selected_streams": section.selected_streams, "excluded_streams": section.excluded_streams,
            "excluded_stream_names": section.excluded_names, "record_limit": section.record_limit_text,
            "rate_limit_info": section.rate_limit_info, "notes": section.notes,
            "decision": section.decision.as_dict() if section.decision else None,
            "suggestion": recommendation_lines(section), "insights": tap_insights(section),
            "runs": [{k: v for k, v in row.items() if k not in ("decision_scope",)} for row in section.rows],
            "error_event_count": len(section.errors),
            "stream_result_count": len(section.stream_results)})
    summary = dict(meta)
    tested = [s for s in sections if not s.skipped]
    summary["totals"] = {
        "taps_total": len(sections), "taps_tested": len(tested),
        "taps_parallel_yes": sum(1 for s in tested if s.decision and s.decision.can_parallel == "YES"),
        "taps_parallel_no": sum(1 for s in tested if s.decision and s.decision.can_parallel == "NO"
                               and s.decision.evaluation_status == "CONCLUSIVE"),
        "taps_inconclusive": sum(1 for s in tested if s.decision and s.decision.can_parallel == "NO"
                                 and s.decision.evaluation_status != "CONCLUSIVE"),
        "taps_skipped": len(sections) - len(tested)}
    summary["taps"] = taps
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(summary, handle, indent=2, sort_keys=False)
        handle.write("\n")


# ----------------------------------------------------------------------------- TXT helpers

def render_table(headers: Sequence[str], rows: Sequence[Sequence[Any]], indent: str = "") -> List[str]:
    cells = [[str(c) for c in row] for row in rows]
    widths = [max([len(h)] + [len(r[i]) for r in cells]) for i, h in enumerate(headers)]
    border = indent + "+" + "+".join("-" * (w + 2) for w in widths) + "+"

    def fmt(values: Sequence[str]) -> str:
        return indent + "|" + "|".join(" " + v.ljust(w) + " " for v, w in zip(values, widths)) + "|"

    lines = [border, fmt(headers), border]
    lines.extend(fmt(r) for r in cells)
    lines.append(border)
    return lines


def _fmt(value: Any, suffix: str = "", digits: int = 2) -> str:
    if value is None or value == "":
        return "n/a"
    if isinstance(value, float):
        return ("%." + str(digits) + "f") % value + suffix
    return str(value) + suffix


def _is_pool(row: Dict[str, Any]) -> bool:
    return row.get("execution_mode") == "stream_pool"


def observations(section: TapSection) -> List[str]:
    rows = [r for r in section.rows if _is_pool(r) and r.get("worker_count") not in ("", None)]
    rows.sort(key=lambda r: int(r["worker_count"]))
    if not rows:
        return ["No stream-pool runs were executed."]
    base = rows[0] if int(rows[0]["worker_count"]) == 1 else None
    lines: List[str] = []
    for row in rows:
        workers = int(row["worker_count"])
        if workers == 1:
            lines.append("1 worker (baseline): %s in %s s, %s/%s streams succeeded (%s limited by the record limit)."
                         % (row.get("benchmark_status"), _fmt(row.get("execution_duration_seconds")),
                            row.get("successful_streams"), row.get("attempted_streams"), row.get("limited_streams") or 0))
            continue
        speed = row.get("speedup")
        verb = "no baseline to compare"
        if speed is not None:
            verb = ("%.2fx faster" % speed) if speed >= 1 else ("%.2fx (slower than baseline)" % speed)
        parts = ["%d workers: %s" % (workers, verb),
                 "max concurrent streams observed %s of %d (%s)" % (row.get("max_observed_concurrency"), workers,
                                                                  row.get("concurrency_verdict"))]
        effective = row.get("effective_workers")
        if effective not in (None, "") and int(effective) < workers:
            parts.append("only %d work units exist, so at most %d streams can run at once - the extra %d worker(s) "
                         "were idle and add no information" % (int(effective), int(effective), workers - int(effective)))
        if base is not None:
            extra_fail = (row.get("failed_streams") or 0) - (base.get("failed_streams") or 0)
            if extra_fail > 0:
                parts.append("%d more failed stream(s) than baseline" % extra_fail)
            if (row.get("http_429_count") or 0) > (base.get("http_429_count") or 0):
                parts.append("introduced %d HTTP 429 response(s)" % (row.get("http_429_count") or 0))
            if (row.get("throttling_count") or 0) > (base.get("throttling_count") or 0):
                parts.append("throttling signals rose to %d" % (row.get("throttling_count") or 0))
            if (row.get("retry_count") or 0) > (base.get("retry_count") or 0):
                parts.append("retries rose to %d" % (row.get("retry_count") or 0))
            if (row.get("rate_limit_near_count") or 0) > (base.get("rate_limit_near_count") or 0):
                parts.append("server flagged 'near rate limit' on %d response(s)" % (row.get("rate_limit_near_count") or 0))
            if (row.get("timeout_count") or 0) > (base.get("timeout_count") or 0):
                parts.append("timeouts rose to %d" % (row.get("timeout_count") or 0))
            if str(row.get("records_match_baseline", "")).startswith("DIFF"):
                parts.append("record counts differ from baseline (%s)" % row.get("records_match_baseline"))
            base_sum, row_sum = base.get("total_stream_execution_seconds"), row.get("total_stream_execution_seconds")
            if base_sum and row_sum and abs(row_sum - base_sum) / base_sum > 0.10:
                parts.append("summed per-stream time was %.0f%% %s than the baseline (%.1fs vs %.1fs), so part of the "
                             "difference is run-to-run API/network variance rather than parallelism - repeat the run "
                             "before relying on the exact figure"
                             % (abs(row_sum - base_sum) / base_sum * 100, "lower" if row_sum < base_sum else "higher",
                                row_sum, base_sum))
        lines.append("; ".join(parts) + ".")
    if base:
        longest, total = base.get("longest_unit_seconds"), base.get("total_stream_execution_seconds")
        if longest and total:
            lines.append("Scheduling is bounded by the longest unit (%s, %.1fs of %.1fs total): speedup cannot exceed ~%.2fx "
                         "with this stream granularity." % (base.get("longest_unit_name"), longest, total, total / longest))
        if base.get("avg_process_startup_seconds") is not None:
            lines.append("Each work unit ran in its own process; average spawn-to-first-request overhead was %.2fs "
                         "(present in every run, so it does not bias the comparison)." % base["avg_process_startup_seconds"])
        if (base.get("limited_streams") or 0):
            lines.append("%s stream(s) were stopped by the record limit; api_requests_after_limit=%s "
                         "(requests started after the limit was reached)." % (
                             base["limited_streams"], base.get("api_requests_after_limit")))
    return lines


def failure_patterns(section: TapSection) -> List[List[str]]:
    """Per failed stream: which worker counts it failed at, and whether that is consistent."""
    all_workers = sorted(section.stream_outcomes)
    ok = ("COMPLETED", "COMPLETED_WITH_LIMIT")
    streams = sorted({s for outcome in section.stream_outcomes.values() for s, st in outcome.items() if st not in ok})
    table: List[List[str]] = []
    for stream in streams:
        failed = [w for w in all_workers if section.stream_outcomes[w].get(stream) not in (None,) + ok]
        passed = [w for w in all_workers if section.stream_outcomes[w].get(stream) in ok]
        if not passed:
            pattern = "CONSISTENT (fails at every worker count, not caused by parallelism)"
        elif 1 in passed:
            pattern = "PARALLEL-ONLY (passes sequentially)"
        else:
            pattern = "INTERMITTENT"
        table.append([stream[:60], ",".join(map(str, failed)), ",".join(map(str, passed)) or "-", pattern])
    return table


# ----------------------------------------------------------------------------- human-readable reports

WIDTH = 100

_RESULT_WORDS = {"SUCCESS": "Success - all streams extracted", "PARTIAL": "Partial - some streams failed",
                 "FAILURE": "Failed", "SKIPPED": "Not run"}
_SAFE_WORDS = {"YES": "Yes", "NO": "No", "BASELINE": "Baseline", "INCONCLUSIVE": "Not conclusive", "N/A": "n/a"}
_RATE_WORDS = {"YES": "Yes", "NO": "No", "UNKNOWN": "Unknown", "N/A": "n/a"}
_CONFIDENCE_WORDS = {"CONCLUSIVE": "Conclusive", "INCONCLUSIVE": "Not conclusive - fix the cause and re-run",
                     "NOT_EVALUATED": "Not tested"}
_CONFIDENCE_SHORT = {"CONCLUSIVE": "Conclusive", "INCONCLUSIVE": "Re-run needed", "NOT_EVALUATED": "Not tested"}

GLOSSARY = [
    "Workers          : parallel processes. Each worker extracts one stream at a time. 1 worker = a normal sequential run.",
    "Faster by        : time with 1 worker divided by time with N workers (2.00x = twice as fast).",
    "Rate limited?    : the API answered 'too many requests' (HTTP 429) or asked the client to slow down.",
    "Safe?            : the run passed every check against the 1-worker run: no extra failed streams, same data, no extra",
    "                   timeouts, and any rate limiting was recovered by the tap's own retries.",
    "Recommended      : the smallest safe worker count that reaches at least 95% of the best speedup.",
    "Baseline         : the 1-worker run. Every other run is compared with it.",
]


def _round(value: Any, digits: int = 1) -> Any:
    if value is None or value == "":
        return ""
    return round(value, digits) if isinstance(value, float) else value


def _wrap(text: str, width: int = WIDTH, indent: str = "  ") -> List[str]:
    return textwrap.wrap(text, width, initial_indent=indent, subsequent_indent=indent) or [indent]


def _bullet(text: str, width: int = WIDTH, bullet: str = "  - ") -> List[str]:
    return textwrap.wrap(text, width, initial_indent=bullet, subsequent_indent=" " * len(bullet)) or [bullet]


def _heading(title: str, width: int = WIDTH) -> List[str]:
    return ["-" * width, title, "-" * width, ""]


def tap_summary(section: TapSection) -> Dict[str, Any]:
    """Plain-language verdict of one tap, shared by the TXT and CSV reports."""
    decision = section.decision
    rows = _pool_rows(section)
    base = next((r for r in rows if int(r["worker_count"]) == 1), None)
    recommended = decision.recommended_workers if decision else 0
    best = next((r for r in rows if int(r["worker_count"]) == recommended), None) if recommended else None
    info: Dict[str, Any] = {"base": base, "best": best, "recommended": recommended, "verdict": "NOT TESTED",
                            "confidence": _CONFIDENCE_WORDS["NOT_EVALUATED"], "headline": ""}
    if section.skipped or decision is None:
        info["headline"] = "NOT TESTED - " + ("; ".join(section.skip_reasons) or "the tap was not benchmarked.")
        return info
    info["confidence"] = _CONFIDENCE_WORDS.get(decision.evaluation_status, decision.evaluation_status)
    last_reason = decision.reasons[-1] if decision.reasons else ""
    if decision.can_parallel == "N/A":
        info["verdict"] = "N/A"
        info["headline"] = ("N/A - this execution has a single work unit (one stream), so worker counts above 1 cannot make "
                            "it faster; it shows the time, errors and throttling of this stream on its own. Parallelism is "
                            "judged in the full-catalog mode.")
        return info
    if decision.can_parallel == "YES":
        info["verdict"] = "YES"
        if best is not None and recommended > 1 and best.get("speedup") is not None and base is not None:
            info["headline"] = "YES - parallel extraction works. Use %d workers: %.2fx faster (%s instead of %s, %s less time)." % (
                recommended, best["speedup"], _fmt(best.get("execution_duration_seconds"), " s", 1),
                _fmt(base.get("execution_duration_seconds"), " s", 1), _fmt(best.get("improvement_percentage"), "%", 1))
        else:
            info["headline"] = "YES - parallel extraction works, but it gave no measurable speedup, so 1 worker is as good."
    elif decision.evaluation_status == "CONCLUSIVE":
        info["verdict"] = "NO"
        info["headline"] = "NO - parallel extraction did not pass the safety checks. Keep 1 worker. %s" % last_reason
    else:
        info["verdict"] = "UNKNOWN"
        info["headline"] = "UNKNOWN - the benchmark could not decide (not a verdict against parallelism). %s" % last_reason
        if "re-run" not in last_reason:
            info["headline"] += " Fix the cause and re-run."
    return info


def _row_comment(row: Dict[str, Any], recommended: int) -> str:
    """One plain sentence describing a single run."""
    mode = row.get("execution_mode")
    if mode == "none":
        return "Not run: " + (row.get("error_summary") or "see the report")[:300]
    if mode == "native_sequential":
        return "The tap's own unmodified single-process run, shown for reference only."
    workers = int(row["worker_count"])
    if workers == 1:
        return "Reference run: one stream at a time. Every other run is compared with this one."
    parts: List[str] = []
    speed = row.get("speedup")
    effective = row.get("effective_workers")
    if effective not in (None, "") and int(effective) == 1:
        parts.append("a single work unit cannot use more than one worker; the difference to the 1-worker run%s is run-to-run "
                     "variation, not an effect of parallelism" % (" (%.2fx)" % speed if speed is not None else ""))
        speed = None
    elif speed is None:
        parts.append("no speedup computed (this run is not comparable with the 1-worker run)")
    elif speed >= 1:
        parts.append("%.2fx faster than 1 worker" % speed)
    else:
        parts.append("slower than 1 worker (%.2fx)" % speed)
    effective = row.get("effective_workers")
    if effective not in (None, "") and int(effective) < workers:
        parts.append("only %d streams can run at once, so %d worker(s) stayed idle" % (
            int(effective), workers - int(effective)))
    if row.get("rate_limit_encountered") == "YES":
        parts.append("rate limiting seen (%s HTTP 429)" % (row.get("http_429_count") or 0))
    if row.get("failed_streams"):
        parts.append("%d stream(s) failed" % row["failed_streams"])
    safe = row.get("worker_count_safe")
    if safe == "NO":
        parts.append("NOT SAFE: %s" % (row.get("worker_safety_notes") or "a safety check failed"))
    elif safe == "YES":
        parts.append("safe to use")
    elif safe == "INCONCLUSIVE":
        parts.append("not conclusive (only network/auth/environment errors)")
    if workers == recommended:
        parts.append("RECOMMENDED")
    return "; ".join(parts) + "."


def _same_data(row: Dict[str, Any]) -> str:
    value = str(row.get("records_match_baseline") or "")
    if value == "MATCH":
        return "Yes"
    if value == "BASELINE":
        return "Baseline"
    if value.startswith("DIFF"):
        return "No - " + value
    return value or "n/a"


def _rate_limit_seen(section: TapSection) -> str:
    flags = {r.get("rate_limit_encountered") for r in _pool_rows(section)}
    if not flags:
        return "n/a"
    if "YES" in flags:
        return "Yes"
    return "Unknown" if "UNKNOWN" in flags else "No"


TAP_CSV_COLUMNS = [
    "Tap", "Can this tap run in parallel?", "Recommended number of workers", "Most workers that worked",
    "Most workers without rate limiting", "Confidence in this answer", "Workers requested",
    "Streams running at once (observed)", "Result", "Duration (seconds)", "Faster than 1 worker (x)",
    "Time saved vs 1 worker (%)", "Efficiency (%)", "Records extracted", "Records per second", "Streams extracted OK",
    "Streams failed", "Streams total", "Streams stopped at record limit", "Rate limited?", "Requests sent",
    "Requests per second", "HTTP 429 responses", "HTTP 429 share of requests (%)", "Throttle signals", "Retries",
    "Timeouts", "HTTP 4xx responses", "HTTP 5xx responses", "Safe to use this worker count?", "Recommended?",
    "Same data as 1-worker run?", "What this means"]

OVERVIEW_CSV_COLUMNS = [
    "Tap", "Can this tap run in parallel?", "Confidence in this answer", "Recommended number of workers",
    "Most workers that worked", "Most workers without rate limiting", "Time with 1 worker (seconds)",
    "Time with recommended workers (seconds)", "Faster than 1 worker (x)", "Time saved (%)", "Rate limiting seen?",
    "Streams tested", "Record limit per stream", "Sampled run?", "Summary", "Details folder"]


def _recommended_text(info: Dict[str, Any]) -> Any:
    if info["verdict"] == "NOT TESTED":
        return "n/a"
    return info["recommended"] if info["recommended"] else "none (keep 1)"


def _tap_csv_row(section: TapSection, row: Dict[str, Any], info: Dict[str, Any]) -> Dict[str, Any]:
    decision = section.decision
    workers = row.get("worker_count")
    is_baseline = _is_pool(row) and workers == 1
    recommended = info["recommended"]
    return {
        "Tap": section.label,
        "Can this tap run in parallel?": info["verdict"],
        "Recommended number of workers": _recommended_text(info),
        "Most workers that worked": decision.max_workers_successfully_tested if decision else 0,
        "Most workers without rate limiting": decision.max_workers_without_rate_limit if decision else 0,
        "Confidence in this answer": info["confidence"],
        "Workers requested": _csv_value(workers),
        "Streams running at once (observed)": _csv_value(row.get("max_observed_concurrency")),
        "Result": _RESULT_WORDS.get(row.get("extraction_status"), row.get("extraction_status") or ""),
        "Duration (seconds)": _round(row.get("execution_duration_seconds")),
        "Faster than 1 worker (x)": 1.0 if is_baseline else _round(row.get("speedup"), 2),
        "Time saved vs 1 worker (%)": 0.0 if is_baseline else _round(row.get("improvement_percentage")),
        "Efficiency (%)": _round(row.get("parallel_efficiency_percentage")),
        "Records extracted": _csv_value(row.get("total_records")),
        "Records per second": _round(row.get("throughput_records_per_second")),
        "Streams extracted OK": _csv_value(row.get("successful_streams")),
        "Streams failed": _csv_value(row.get("failed_streams")),
        "Streams total": _csv_value(row.get("total_streams")),
        "Streams stopped at record limit": _csv_value(row.get("limited_streams")),
        "Rate limited?": _RATE_WORDS.get(row.get("rate_limit_encountered"), row.get("rate_limit_encountered") or ""),
        "Requests sent": _csv_value(row.get("api_request_count")),
        "Requests per second": _round(requests_per_second(row)),
        "HTTP 429 responses": _csv_value(row.get("http_429_count")),
        "HTTP 429 share of requests (%)": _round(request_share_429(row)),
        "Throttle signals": _csv_value(row.get("throttling_count")),
        "Retries": _csv_value(row.get("retry_count")),
        "Timeouts": _csv_value(row.get("timeout_count")),
        "HTTP 4xx responses": _csv_value(row.get("http_4xx_count")),
        "HTTP 5xx responses": _csv_value(row.get("http_5xx_count")),
        "Safe to use this worker count?": _SAFE_WORDS.get(row.get("worker_count_safe"), row.get("worker_count_safe") or ""),
        "Recommended?": "YES - best choice" if _is_pool(row) and recommended and workers == recommended else "",
        "Same data as 1-worker run?": _same_data(row) if _is_pool(row) else "",
        "What this means": _row_comment(row, recommended)}


def write_tap_csv(path: str, section: TapSection) -> None:
    """Spreadsheet-friendly results of one tap: plain column names, one row per run."""
    write_comparison_csv(path, [section])


def write_comparison_csv(path: str, sections: Sequence[TapSection]) -> int:
    """One row per tap and worker count, plain column names (the table management compares)."""
    count = 0
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TAP_CSV_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for section in sections:
            info = tap_summary(section)
            for row in section.rows:
                writer.writerow(_tap_csv_row(section, row, info))
                count += 1
    return count


def write_overview_csv(path: str, sections: Sequence[TapSection]) -> None:
    """One row per tap."""
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=OVERVIEW_CSV_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for section in sections:
            info = tap_summary(section)
            decision, base, best = section.decision, info["base"], info["best"]
            recommended = info["recommended"]
            sampled = any("SAMPLED" in note for note in section.notes)
            writer.writerow({
                "Tap": section.label, "Can this tap run in parallel?": info["verdict"],
                "Confidence in this answer": info["confidence"],
                "Recommended number of workers": _recommended_text(info),
                "Most workers that worked": decision.max_workers_successfully_tested if decision else 0,
                "Most workers without rate limiting": decision.max_workers_without_rate_limit if decision else 0,
                "Time with 1 worker (seconds)": _round(base.get("execution_duration_seconds")) if base else "",
                "Time with recommended workers (seconds)": _round(best.get("execution_duration_seconds")) if best else "",
                "Faster than 1 worker (x)": _round(best.get("speedup"), 2) if best and recommended > 1 else "",
                "Time saved (%)": _round(best.get("improvement_percentage")) if best and recommended > 1 else "",
                "Rate limiting seen?": _rate_limit_seen(section),
                "Streams tested": _csv_value(base.get("total_streams")) if base else "",
                "Record limit per stream": section.record_limit_text if not section.skipped else "",
                "Sampled run?": ("Yes" if sampled else "No") if not section.skipped else "",
                "Summary": info["headline"], "Details folder": section.rel_folder + "/"})


def _technical_lines(section: TapSection) -> List[str]:
    """The full measurement tables and decision reasoning (for engineers)."""
    decision = section.decision
    lines: List[str] = []
    headers = ["Workers", "Mode", "Status", "Duration", "Speedup", "Improvement", "Success", "Failed", "Limited",
               "Records", "Rec/s", "429", "Throttle", "Retries", "4xx", "5xx", "Timeouts", "MaxConc", "RateLimit", "Safe"]
    table_rows = []
    for row in section.rows:
        table_rows.append([
            _fmt(row.get("worker_count")),
            {"stream_pool": "pool", "native_sequential": "native"}.get(row.get("execution_mode"), row.get("execution_mode")),
            row.get("benchmark_status"), _fmt(row.get("execution_duration_seconds"), " s", 1),
            _fmt(row.get("speedup"), "x"), _fmt(row.get("improvement_percentage"), "%"),
            _fmt(row.get("success_rate_percentage"), "%", 1), _fmt(row.get("failed_streams")),
            _fmt(row.get("limited_streams")), _fmt(row.get("total_records")),
            _fmt(row.get("throughput_records_per_second"), "", 1), _fmt(row.get("http_429_count")),
            _fmt(row.get("throttling_count")), _fmt(row.get("retry_count")), _fmt(row.get("http_4xx_count")),
            _fmt(row.get("http_5xx_count")), _fmt(row.get("timeout_count")), _fmt(row.get("max_observed_concurrency")),
            row.get("rate_limit_encountered") or "-", row.get("worker_count_safe") or "-"])
    lines += render_table(headers, table_rows) + [""]

    lines.append("Concurrency validation (from stream start/end timestamps):")
    conc_rows = [[_fmt(r.get("worker_count")), _fmt(r.get("max_observed_concurrency")),
                  _fmt(r.get("avg_observed_concurrency")), _fmt(r.get("total_stream_execution_seconds"), " s", 1),
                  _fmt(r.get("execution_duration_seconds"), " s", 1), _fmt(r.get("parallel_efficiency_percentage"), "%", 1),
                  r.get("concurrency_verdict"), _fmt(r.get("records_match_baseline"))] for r in section.rows]
    lines += render_table(["Workers", "MaxConc", "AvgConc", "Sum stream time", "Wall clock", "Efficiency",
                           "Verdict", "Records vs baseline"], conc_rows, "  ") + [""]

    if decision:
        lines += ["Decision detail (decision basis: %s)" % decision.basis, "", "Reasons:"]
        lines += ["- " + r for r in decision.reasons]
        for warning in decision.warnings:
            lines.append("- Note: " + warning)
        lines.append("")
    lines.append("Observations:")
    lines += ["- " + o for o in observations(section)]
    if decision and decision.technical_findings:
        lines += ["", "Technical validation (code inspection + execution model):"]
        lines += ["- " + f for f in decision.technical_findings]
    for note in section.notes:
        lines += ["", "Note: " + note]
    lines.append("")
    return lines


def speed_table_lines(section: TapSection, recommended: int, indent: str = "  ") -> List[str]:
    """Table 1: speed, efficiency, data consistency and the safety verdict per worker count."""
    table_rows = []
    footnote = False
    for row in _pool_rows(section):
        workers = int(row["worker_count"])
        effective = row.get("effective_workers")
        capped = effective not in (None, "") and int(effective) < workers
        footnote = footnote or capped
        is_base = workers == 1
        table_rows.append([
            "%d%s" % (workers, "*" if capped else ""), _fmt(row.get("execution_duration_seconds"), " s", 1),
            "baseline" if is_base else _fmt(row.get("speedup"), "x"),
            "-" if is_base else _fmt(row.get("improvement_percentage"), "%", 1),
            _fmt(row.get("parallel_efficiency_percentage"), "%", 0) if not is_base else "-",
            "%s of %s" % (_fmt(row.get("successful_streams")), _fmt(row.get("total_streams"))),
            _fmt(row.get("total_records")), _same_data(row), _SAFE_WORDS.get(row.get("worker_count_safe"), "-"),
            "<== BEST" if recommended and workers == recommended else ""])
    lines = render_table(["Workers", "Time", "Faster by", "Time saved", "Efficiency", "Streams OK", "Records",
                          "Same data?", "Safe?", "Pick"], table_rows, indent)
    if footnote:
        lines.append(indent + "* more workers than streams: only the number of streams can run at once, the rest stay idle.")
    return lines


def risk_table_lines(section: TapSection, indent: str = "  ") -> List[str]:
    """Table 2: rate limits, API load and errors per worker count."""
    table_rows = []
    for row in _pool_rows(section):
        share = request_share_429(row)
        table_rows.append([
            _fmt(row.get("worker_count")), _RATE_WORDS.get(row.get("rate_limit_encountered"), "-"),
            _fmt(row.get("api_request_count")), _fmt(requests_per_second(row), "", 1), _fmt(row.get("http_429_count")),
            _fmt(share, "%", 1), _fmt(row.get("throttling_count")), _fmt(row.get("retry_count")),
            _fmt(row.get("timeout_count")), _fmt(row.get("http_4xx_count")), _fmt(row.get("http_5xx_count")),
            _fmt(row.get("failed_streams"))])
    return render_table(["Workers", "Rate limited?", "Requests", "Req/s", "HTTP 429", "429 share", "Throttle signals",
                         "Retries", "Timeouts", "4xx", "5xx", "Failed streams"], table_rows, indent)


def write_tap_txt(path: str, section: TapSection, meta: Dict[str, Any]) -> None:
    """The human-readable report of one tap: the answer first, the technical detail last."""
    width = WIDTH
    info = tap_summary(section)
    decision = section.decision
    base, best, recommended = info["base"], info["best"], info["recommended"]
    tested = not section.skipped and decision is not None
    lines: List[str] = ["=" * width, ("PARALLELISM REPORT: %s" % section.label).center(width), "=" * width, "",
                        "Run ID               : %s" % meta.get("run_id"),
                        "Execution            : %s (%s: %s%s)" % (
                            section.label, section.scope.mode, section.scope.name,
                            ", iteration %d of %d" % (section.scope.iteration, section.scope.iterations_total)
                            if section.scope.iterations_total > 1 else ""),
                        "Run started          : %s" % meta.get("started"),
                        "Worker counts tested : %s" % ", ".join(map(str, meta.get("workers", []))), ""]
    if tested:
        from management_report import management_lines  # pylint: disable=import-outside-toplevel
        # (imported lazily: management_report itself imports this module)
        lines += management_lines(section, meta)
    else:
        lines += _heading("THE ANSWER") + _wrap(info["headline"]) + [""]

    if not tested:
        lines += _heading("WHY THE TAP WAS NOT TESTED")
        for reason in section.skip_reasons:
            lines += _bullet(reason)
        lines += [""]
        lines += _wrap("This is not a verdict on parallelism: the tap was never benchmarked. Fix the cause above, check it "
                       "with 'python benchmark.py --dry-run --taps %s' and run the benchmark again." % section.tap_name) + [""]
    else:
        if best is not None and recommended > 1 and best.get("speedup") is not None and base is not None:
            speed = "%.2fx faster (%s -> %s, %s less time)" % (
                best["speedup"], _fmt(base.get("execution_duration_seconds"), " s", 1),
                _fmt(best.get("execution_duration_seconds"), " s", 1), _fmt(best.get("improvement_percentage"), "%", 1))
        else:
            speed = "no gain over 1 worker" if recommended == 1 else "n/a"
        lines += _heading("DECISION DETAILS")
        lines += ["  Can parallel extraction be done?      : %s" % info["verdict"],
                  "  Recommended number of workers         : %s%s" % (recommended, {
                      0: "  (none: no safe parallel setup, keep 1)", 1: "  (parallel works but gives no gain)"}.get(recommended, "")),
                  "  Speed at the recommended workers      : %s" % speed,
                  "  Most workers that worked              : %s" % decision.max_workers_successfully_tested,
                  "  Most workers without rate limiting    : %s" % decision.max_workers_without_rate_limit,
                  "  Confidence in this answer             : %s" % info["confidence"], ""]

        lines += _heading("WHAT WAS TESTED")
        lines += ["  Streams benchmarked    : %d  (not selected in the catalog and therefore skipped: %d)" % (
                      section.selected_streams, section.excluded_streams),
                  "  Record limit           : %s per stream" % section.record_limit_text,
                  "  Documented API limit   : %s" % section.rate_limit_info, ""]

        lines += _heading("COMPARISON BY NUMBER OF WORKERS")
        lines.append("Table 1 - speed, data and safety (compared with the 1-worker run):")
        lines += speed_table_lines(section, recommended) + [""]
        lines.append("Table 2 - rate limits, API load and errors:")
        lines += risk_table_lines(section) + [""]
        lines.append("What happened in each run (full detail: workers_<N>/report.txt in this folder):")
        for row in section.rows:
            if _is_pool(row):
                lines += _bullet("%s worker%s: %s" % (row["worker_count"], "" if row["worker_count"] == 1 else "s",
                                                      _row_comment(row, recommended)), width)
        lines.append("")

        lines += _heading("INSIGHTS")
        insights = tap_insights(section)
        for sentence in insights:
            lines += _bullet(sentence, width)
        if not insights:
            lines.append("  No insights: nothing could be measured.")
        lines.append("")

        lines += _heading("PROBLEMS FOUND")
        failures = failure_patterns(section)
        category_totals: Dict[str, int] = {}
        for error in section.errors:
            category_totals[error.category] = category_totals.get(error.category, 0) + 1
        if failures:
            lines.append("  Streams that failed:")
            lines += render_table(["Stream", "Failed at workers", "Passed at workers", "Pattern"], failures, "  ")
        if category_totals:
            lines += ["  Error / throttle events by category (all runs): " +
                      ", ".join("%s=%d" % kv for kv in sorted(category_totals.items())) + "  (see errors.csv)"]
        if not failures and not category_totals:
            lines.append("  None: no failed streams, no HTTP errors, no rate limiting.")
        lines.append("")

    lines += _heading("TECHNICAL DETAILS (for engineers; the answer above does not need them)")
    lines += _technical_lines(section) if tested else ["  Not applicable: the tap was not benchmarked.", ""]
    lines += _heading("HOW TO READ THIS REPORT") + ["  " + g for g in GLOSSARY] + [
        "", "  Timings come from one run per worker count and vary with API load; repeat before relying on exact numbers.", ""]
    lines += _heading("FILES")
    lines += ["  In this folder (results/%s/%s/):" % (meta.get("run_id"), section.rel_folder),
              "    parallelism_report.txt          this report",
              "    parallelism_report.csv          every metric, one row per worker count (spreadsheet / scripts)",
              "    parallelism_report_columns.txt  what every column of the CSV means (unit, source, how to read it)",
              "    logs_<tap>/workers_<N>.log      the log of each worker configuration",
              "    workers_<N>/                    one folder per worker count: report.txt, streams.csv, errors.csv,",
              "                                    logs/run.log and logs/worker_<k>.log (one log file per worker)",
              "    parallelism_report_full.csv     every framework value (for scripts)",
              "    stream_level_results.csv     one row per stream and worker count",
              "    errors.csv                   every HTTP error, throttle event and failed stream",
              "    artifacts/                   merged Singer output, per-stream stderr and HTTP events",
              "  Raw run logs: logs/%s/%s/%s" % (section.tap_name, meta.get("run_id"),
                                                 section.scope.log_suffix(section.tap_name)),
              "  Every execution of the session (all scopes and iterations): consolidated_report.txt / .csv in the run folder.",
              "=" * width, ""]
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))


def write_overview_txt(path: str, sections: Sequence[TapSection], meta: Dict[str, Any]) -> None:
    """One page for the whole run: a verdict per tap, with a pointer to each tap's own folder."""
    width = WIDTH
    infos = {s.label: tap_summary(s) for s in sections}
    count = {v: sum(1 for i in infos.values() if i["verdict"] == v) for v in ("YES", "NO", "UNKNOWN", "NOT TESTED")}
    lines: List[str] = ["=" * width, "PARALLELISM BENCHMARK: OVERVIEW OF ALL TAPS".center(width), "=" * width, "",
                        "Run ID               : %s" % meta.get("run_id"),
                        "Started              : %s" % meta.get("started"),
                        "Finished             : %s" % meta.get("finished"),
                        "Worker counts tested : %s" % ", ".join(map(str, meta.get("workers", []))),
                        "Time limits          : %ss per run, %ss per stream" % (
                            meta.get("timeout_seconds"), meta.get("stream_timeout_seconds")), ""]
    lines += _wrap("How it works: every selected stream (with its child streams) is extracted by the unmodified tap in its "
                   "own process. N workers take streams from one queue, so N streams are extracted at the same time. "
                   "Each worker count is compared with the 1-worker run. Record limits and stream samples are the "
                   "same for every worker count.", width, "") + [""]

    lines += _heading("RESULT PER TAP")
    rows = []
    for section in sections:
        info = infos[section.label]
        base, best, recommended = info["base"], info["best"], info["recommended"]
        gain = best is not None and recommended > 1 and best.get("speedup") is not None
        rows.append([section.label, info["verdict"], recommended if info["verdict"] != "NOT TESTED" else "-",
                     _fmt(best.get("speedup"), "x") if gain else "-",
                     "%s -> %s" % (_fmt(base.get("execution_duration_seconds"), " s", 1),
                                  _fmt(best.get("execution_duration_seconds"), " s", 1)) if gain and base else "-",
                     _rate_limit_seen(section),
                     "Not tested" if section.skipped or section.decision is None
                     else _CONFIDENCE_SHORT.get(section.decision.evaluation_status, section.decision.evaluation_status),
                     section.rel_folder + "/"])
    lines += render_table(["Tap", "Parallel?", "Use workers", "Faster by", "Time (1 worker -> best)", "Rate limited?",
                           "Confidence", "Details in folder"], rows)
    lines += ["", "Taps tested: %d of %d.   YES: %d   NO: %d   UNKNOWN (re-run needed): %d   NOT TESTED: %d" % (
        len(sections) - count["NOT TESTED"], len(sections), count["YES"], count["NO"], count["UNKNOWN"],
        count["NOT TESTED"]), ""]
    gains = [i["best"]["improvement_percentage"] for i in infos.values()
             if i["best"] is not None and i["recommended"] > 1 and i["best"].get("improvement_percentage") is not None]
    if gains:
        lines += ["Average time saved at the recommended worker counts: %.1f%% (over %d tap(s))." % (
            sum(gains) / len(gains), len(gains)), ""]

    lines += _heading("ANSWER FOR EACH TAP")
    for section in sections:
        lines.append("%s" % section.label)
        lines += _wrap(infos[section.label]["headline"], width, "    ") + [""]

    lines += _heading("COMPARISON BY NUMBER OF WORKERS (every tested tap)")
    shown = False
    for section in sections:
        if section.skipped or section.decision is None or not _pool_rows(section):
            continue
        shown = True
        recommended = infos[section.label]["recommended"]
        compact = []
        for row in _pool_rows(section):
            workers = int(row["worker_count"])
            compact.append([
                workers, _fmt(row.get("execution_duration_seconds"), " s", 1),
                "baseline" if workers == 1 else _fmt(row.get("speedup"), "x"),
                "-" if workers == 1 else _fmt(row.get("improvement_percentage"), "%", 1),
                _RATE_WORDS.get(row.get("rate_limit_encountered"), "-"), _fmt(row.get("http_429_count")),
                _fmt(request_share_429(row), "%", 1), _fmt(row.get("retry_count")), _fmt(row.get("timeout_count")),
                _fmt(row.get("failed_streams")), _SAFE_WORDS.get(row.get("worker_count_safe"), "-"),
                "<== BEST" if recommended and workers == recommended else ""])
        lines.append("%s  (suggested: %s)" % (section.label, "%d workers" % recommended if recommended else "keep 1 worker"))
        lines += render_table(["Workers", "Time", "Faster by", "Time saved", "Rate limited?", "HTTP 429", "429 share",
                               "Retries", "Timeouts", "Failed streams", "Safe?", "Pick"], compact, "  ")
        for sentence in tap_insights(section)[:3]:
            lines += _bullet(sentence, width)
        lines.append("")
    if not shown:
        lines += ["  No tap produced a worker comparison.", ""]

    problem = [s for s in sections if infos[s.label]["verdict"] in ("NO", "UNKNOWN", "NOT TESTED")]
    lines += _heading("WHY SOME TAPS ARE NOT A CLEAR YES")
    if not problem:
        lines += ["  Every tap was tested and parallel extraction works for all of them.", ""]
    for section in problem:
        verdict = infos[section.label]["verdict"]
        lines.append("%s: %s" % (section.label, {
            "NO": "NO (conclusive)", "UNKNOWN": "UNKNOWN (not evidence against parallel extraction; fix the cause and re-run)",
            "NOT TESTED": "NOT TESTED (%s)" % section.status}[verdict]))
        reasons = section.skip_reasons if section.skipped else (section.decision.reasons if section.decision else [])
        for reason in reasons:
            lines += _bullet(reason, width, "  * ")
        lines.append("")

    lines += _heading("HOW TO READ THE RESULTS") + ["  " + g for g in GLOSSARY] + [""]
    lines += _heading("WHERE TO FIND THINGS")
    lines += ["  This folder (results/%s/):" % meta.get("run_id"),
              "    parallelism_report.txt   this overview",
              "    parallelism_report.csv   one row per tap (or per execution when several scopes/iterations ran)",
              "    consolidated_report.txt  ALL executions of the session: worker counts, full catalog vs single streams,",
              "                             stream ranking, failures, rate limiting, iterations",
              "    consolidated_report.csv  one row per execution and worker count (every execution in one table)",
              "    worker_comparison.csv    one row per tap and worker count (all taps in one table)",
              "    execution_summary.json   everything in machine-readable form",
              "    config_used.json         the settings used for this run",
              "    <tap name>[__<mode>__<scope>[__iter<k>]]/   one folder per execution, containing:",
              "        parallelism_report.txt / .csv   summary of that tap: suggestion, comparison tables, insights",
              "        workers_<N>/                    one folder per worker count: report.txt, streams.csv, errors.csv,",
              "                                        logs/run.log and logs/worker_<k>.log (one log per worker)",
              "        parallelism_report_full.csv     every measured value (for scripts)",
              "        stream_level_results.csv        one row per stream and worker count",
              "        errors.csv                      every HTTP error, throttle event and failed stream",
              "        artifacts/                      merged Singer output, per-stream stderr, HTTP events",
              "  Raw run logs: logs/<tap name>/%s/[<mode>__<scope>[__iter<k>]/]" % meta.get("run_id"), "",
              "Timings come from one run per worker count and vary with API load.", "=" * width, ""]
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))
