"""Management-facing deliverables of one tap: the CSV (one row per worker count), its column dictionary,
the executive sections of ``parallelism_report.txt`` and the per-configuration folders ``logs_<tap>/`` (logs)
and ``output_<tap>/`` (Singer output of the sync run).

Everything is derived from the report rows the framework already builds (``metrics.run_metrics`` + ``decision``), so it
works for every tap. The CSV columns and their documentation come from ONE list (``COLUMNS``) and cannot drift apart.
An EMPTY CSV cell always means "not measurable / not applicable"; a measured zero is written as ``0``.
"""
from __future__ import annotations

import csv
import os
import shutil
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

from config import FRAMEWORK_DIR
from insights import pool_rows, recommendation_lines, request_share_429, requests_per_second
from report_generator import (WIDTH, TapSection, _bullet, _fmt, _heading, _same_data, _wrap, render_table, tap_summary)

MEASURED, DERIVED, CONFIGURED, LABEL = "Measured", "Derived", "Configured", "Label"
COLUMNS_DOC = "parallelism_report_columns.txt"
REPORT_CSV_NAME = "parallelism_report.csv"
_STATUS_CODE = {"SUCCESS": "SUCCESS", "PARTIAL": "PARTIAL_SUCCESS", "FAILURE": "FAILED", "SKIPPED": "NOT_RUN"}
_STATUS_TEXT = {"SUCCESS": "Success", "PARTIAL": "Partial Success", "FAILURE": "Failed", "SKIPPED": "Not run"}
PLATEAU_SHARE = 0.95      # same rule as the decision: a count within 95% of the best speedup is "as fast"


@dataclass(frozen=True)
class Column:
    name: str
    kind: str
    unit: str
    meaning: str
    how: str
    interpret: str
    get: Callable[[Dict[str, Any], Dict[str, Any]], Any]


def _key(name: str) -> Callable[[Dict[str, Any], Dict[str, Any]], Any]:
    return lambda row, ctx: row.get(name)


def _baseline_or(name: str, baseline_value: float) -> Callable[[Dict[str, Any], Dict[str, Any]], Any]:
    def get(row: Dict[str, Any], _ctx: Dict[str, Any]) -> Any:
        if row.get("execution_mode") == "stream_pool" and row.get("worker_count") == 1:
            return baseline_value
        return row.get(name)
    return get


def _error_count(row: Dict[str, Any], _ctx: Dict[str, Any]) -> Any:
    failed, process = row.get("api_failed_request_count"), row.get("extraction_error_count")
    return None if failed is None or process is None else failed + process


def _is_pool(row: Dict[str, Any]) -> bool:
    return row.get("execution_mode") == "stream_pool"


def _recommended(row: Dict[str, Any], ctx: Dict[str, Any]) -> str:
    return "YES" if _is_pool(row) and ctx["recommended"] and row.get("worker_count") == ctx["recommended"] else "NO"


def _status_code(row: Dict[str, Any], _ctx: Dict[str, Any]) -> str:
    return _STATUS_CODE.get(row.get("extraction_status"), "FAILED")


def _log_file(row: Dict[str, Any], ctx: Dict[str, Any]) -> Any:
    return "%s/workers_%d.log" % (ctx["log_folder"], row["worker_count"]) if _is_pool(row) and ctx["has_logs"] else None


def _output_file(row: Dict[str, Any], ctx: Dict[str, Any]) -> Any:
    if not (_is_pool(row) and ctx.get("has_output") and row.get("output_file")):
        return None
    return "%s/%s" % (ctx["output_folder"], output_file_name(row["worker_count"]))


COLUMNS: List[Column] = [
    Column("tap_name", LABEL, "text", "Name of the tap that was benchmarked.", "Taken from the tap registry.",
           "Identifies the tap when several CSV files are combined.", _key("tap_name")),
    Column("run_id", LABEL, "text", "Identifier of the benchmark run (timestamp).",
           "Generated when the run starts; also the name of the results folder.",
           "All rows with the same run_id were measured in the same run.", _key("run_id")),
    Column("selection_mode", CONFIGURED, "full_catalog / stream_by_stream", "How the streams of this execution were selected.",
           "full_catalog = all selected streams together for each worker count; stream_by_stream = one stream (with the "
           "child streams the tap emits through it) benchmarked alone. Set with execution_mode / --execution-mode.",
           "Only compare rows with the same selection_mode and scope.", _key("selection_mode")),
    Column("scope", CONFIGURED, "text", "What was benchmarked: 'catalog' (all selected streams), 'custom' (the explicit stream "
           "list) or the name of the single stream.", "Set by the execution mode and the streams list of the config file.",
           "Together with selection_mode and iteration it identifies the execution.", _key("scope")),
    Column("iteration", CONFIGURED, "number", "Repetition number of this execution (1 when iterations = 1).",
           "Set with iterations / --iterations; every repetition runs in its own folder.",
           "Rows of the same scope with different iterations show run-to-run variation.", _key("iteration")),
    Column("results_folder", LABEL, "relative path", "Folder of this execution below the run folder.",
           "<tap>[__<mode>__<scope>[__iter<k>]]; plain <tap> for the default full-catalog execution.",
           "Open it for the full report, logs and errors of this row.", _key("results_folder")),
    Column("worker_count", CONFIGURED, "workers", "Number of parallel workers requested for this configuration.",
           "Set with --workers or the 'workers' list of the config file. Each worker extracts one stream at a time.",
           "1 is the sequential baseline every other row is compared with.", _key("worker_count")),
    Column("effective_workers", DERIVED, "workers", "Workers that could actually be busy.",
           "min(worker_count, number of independent work units). A work unit is one stream plus its child streams.",
           "Lower than worker_count means the extra workers had nothing to do: they add no speed.",
           _key("effective_workers")),
    Column("execution_mode", LABEL, "text", "How the run was executed: stream_pool (the benchmark) or native_sequential "
           "(optional reference: the tap's own single-process sync).", "Set by the framework.",
           "Compare only stream_pool rows with each other.", _key("execution_mode")),
    Column("start_time", MEASURED, "UTC timestamp (RFC 3339)", "When this configuration started.",
           "Clock time when the first worker was started.", "Use with end_time to find the run in the logs.",
           _key("start_time")),
    Column("end_time", MEASURED, "UTC timestamp (RFC 3339)", "When this configuration finished.",
           "Clock time when the last worker finished (or the run was stopped).", "", _key("end_time")),
    Column("execution_duration_seconds", MEASURED, "seconds", "Wall-clock time of the whole configuration.",
           "end_time - start_time, measured around the worker pool (includes process start-up of every stream).",
           "Smaller is better. One run per worker count: repeat the benchmark before relying on small differences.",
           _key("execution_duration_seconds")),
    Column("speedup_vs_1_worker", DERIVED, "factor (x)", "How many times faster than the 1-worker run.",
           "duration of the 1-worker run / duration of this run. Left empty when the run is not like-for-like "
           "(it failed, or extracted fewer streams than the baseline).",
           "2.0 = twice as fast. Below 1.0 = slower than sequential. Empty = not comparable.",
           _baseline_or("speedup", 1.0)),
    Column("time_saved_vs_1_worker_percent", DERIVED, "percent", "Share of the baseline time that was saved.",
           "(baseline duration - this duration) / baseline duration * 100.",
           "50 = half the time. Negative = slower than the baseline.", _baseline_or("improvement_percentage", 0.0)),
    Column("parallel_efficiency_percent", DERIVED, "percent", "How well the workers were used compared with perfect scaling.",
           "speedup / effective_workers * 100.", "100 = perfect scaling. A falling value shows diminishing returns.",
           _baseline_or("parallel_efficiency_percentage", 100.0)),
    Column("total_records", MEASURED, "records", "Records extracted (Singer RECORD messages written by the tap).",
           "Counted on the tap's output while it streams.",
           "Should be identical for every worker count; a difference means the runs were not comparable "
           "(see same_data_as_baseline).", _key("total_records")),
    Column("records_in_failed_streams", MEASURED, "records", "Records emitted by streams that then failed.",
           "Sum of the records of failed or timed-out streams.",
           "These records were extracted but their stream did not finish, so the data is incomplete.",
           _key("records_in_failed_streams")),
    Column("failed_records", MEASURED, "records", "Records rejected individually.",
           "Singer taps do not report per-record failures, so the framework cannot measure it: ALWAYS EMPTY (unavailable). "
           "Use streams_failed and records_in_failed_streams instead.",
           "Empty means 'not measurable', NOT zero.", lambda row, ctx: None),
    Column("throughput_records_per_second", DERIVED, "records/second", "Extraction speed.",
           "total_records / execution_duration_seconds.", "Higher is better.", _key("throughput_records_per_second")),
    Column("streams_total", MEASURED, "streams", "Streams selected for this benchmark.",
           "Streams in the catalog that were selected and scheduled.", "The same for every worker count.",
           _key("total_streams")),
    Column("streams_succeeded", MEASURED, "streams", "Streams extracted successfully (including stopped at the record limit).",
           "Streams whose process finished normally.", "Equal to streams_total for a fully successful run.",
           _key("successful_streams")),
    Column("streams_failed", MEASURED, "streams", "Streams that failed or timed out.",
           "Streams whose process exited with an error or exceeded the stream timeout.",
           "Any value above the 1-worker run is a reliability problem of that worker count.", _key("failed_streams")),
    Column("streams_not_attempted", MEASURED, "streams", "Streams never started because scheduling stopped early.",
           "Streams left in the queue when the run was stopped (e.g. fail-fast, run timeout).",
           "Non-zero means the run is incomplete.", _key("not_attempted_streams")),
    Column("api_requests_total", MEASURED, "requests", "HTTP requests the tap sent to the API.",
           "Every call of requests.Session.send in the tap process is recorded (one event per request).",
           "Empty = the tap's HTTP traffic could not be instrumented. Retries count as separate requests.",
           _key("api_request_count")),
    Column("api_requests_successful", MEASURED, "requests", "Requests answered with a status below 400.",
           "Requests with a response and HTTP status < 400.", "", _key("api_successful_request_count")),
    Column("api_requests_failed", DERIVED, "requests", "Requests that failed.",
           "api_requests_total - api_requests_successful (HTTP 4xx/5xx plus connection errors and timeouts).",
           "A recovered HTTP 429 still counts here: it was a failed request that the tap retried.",
           _key("api_failed_request_count")),
    Column("api_requests_per_second", DERIVED, "requests/second", "Load placed on the API.",
           "api_requests_total / execution_duration_seconds.",
           "Compare with the API's documented limit. A rising value with no speedup means wasted load.",
           lambda row, ctx: requests_per_second(row)),
    Column("api_avg_response_ms", DERIVED, "milliseconds", "Average time to receive a response.",
           "Sum of request durations / api_requests_total.", "A rise with more workers means the API slows down under load.",
           _key("api_avg_response_ms")),
    Column("api_max_response_ms", MEASURED, "milliseconds", "Slowest single request.", "Largest request duration.",
           "Very large values point to timeouts or API stalls.", _key("api_max_response_ms")),
    Column("http_429_count", MEASURED, "responses", "HTTP 429 (Too Many Requests) responses.",
           "Requests whose status was 429.", "0 = no explicit rate limiting. Any value > 0 means the API pushed back.",
           _key("http_429_count")),
    Column("http_429_share_percent", DERIVED, "percent", "Share of requests that were HTTP 429.",
           "http_429_count / api_requests_total * 100.", "Above 10% is treated as excessive by the benchmark.",
           lambda row, ctx: request_share_429(row)),
    Column("throttling_events", MEASURED, "events", "Signals that the API asked the client to slow down.",
           "Requests with HTTP 429, a Retry-After header, or an exhausted quota header.",
           "Includes 429s. Compare with http_429_count to see softer throttling.", _key("throttling_count")),
    Column("retry_attempts", MEASURED, "retries", "Retries performed by the tap's own backoff logic.",
           "Number of 'Backing off ...' messages logged by the backoff library.",
           "Empty = unavailable. More retries with more workers = the API is struggling.", _key("retry_count")),
    Column("retry_delay_total_seconds", MEASURED, "seconds", "Total waiting time announced by the retries.",
           "Sum of the 'for N s' waits in the backoff messages (summed over all workers, so it can exceed the run time).",
           "Time workers spent waiting instead of extracting.", _key("retry_delay_seconds")),
    Column("retries_given_up", MEASURED, "events", "Retry sequences that were abandoned.",
           "Number of 'Giving up ...' messages logged by the backoff library.",
           "Any value > 0 means a request failed for good.", _key("giveup_count")),
    Column("http_4xx_count", MEASURED, "responses", "Client-error responses (400-499, including 429).",
           "Requests with a 4xx status.", "", _key("http_4xx_count")),
    Column("http_5xx_count", MEASURED, "responses", "Server-error responses (500-599).", "Requests with a 5xx status.",
           "Growth with more workers suggests the server is overloaded.", _key("http_5xx_count")),
    Column("timeout_count", MEASURED, "events", "Timeouts.",
           "Request timeouts and HTTP 408/504 responses, plus streams that exceeded the stream timeout.", "",
           _key("timeout_count")),
    Column("network_error_count", MEASURED, "events", "Connection errors that were not timeouts.",
           "Requests that raised an exception other than a timeout.", "", _key("network_error_count")),
    Column("extraction_error_count", MEASURED, "events", "Errors that stopped a stream.",
           "Process-level errors found in the tap's stderr / exit code (extraction or unknown errors).", "",
           _key("extraction_error_count")),
    Column("error_count", DERIVED, "events", "All errors of the configuration.",
           "api_requests_failed + extraction_error_count.", "0 = a clean run.", _error_count),
    Column("max_observed_concurrency", MEASURED, "streams", "Most streams that really ran at the same time.",
           "Peak overlap of the stream process intervals.", "Should reach effective_workers; lower means idle workers.",
           _key("max_observed_concurrency")),
    Column("worker_utilisation_percent", DERIVED, "percent", "Share of the available worker time that was spent extracting.",
           "total stream run time / (effective_workers * execution_duration_seconds) * 100.",
           "Low values mean workers waited for one long stream (the bottleneck stream limits the speedup).",
           _key("worker_utilisation_percentage")),
    Column("worker_idle_seconds", DERIVED, "seconds", "Worker time with nothing to do.",
           "effective_workers * execution_duration_seconds - total stream run time (summed over workers).", "",
           _key("worker_idle_seconds")),
    Column("cpu_time_seconds", MEASURED, "seconds", "CPU time used by the tap processes.",
           "User + kernel CPU time of every tap process, read by the worker launcher when the process ends. "
           "Empty when no process could report it (killed process or unsupported platform).",
           "Compare with the duration: it shows how CPU-bound the extraction is.", _key("cpu_seconds")),
    Column("cpu_utilisation_percent", DERIVED, "percent of one CPU core", "Average CPU load of the tap processes.",
           "cpu_time_seconds / execution_duration_seconds * 100.",
           "100 = one full core; above 100 = several cores. Does not include the benchmark tool itself.",
           _key("cpu_utilisation_percentage")),
    Column("peak_process_memory_mb", MEASURED, "megabytes", "Largest memory footprint of a single tap process.",
           "Peak working set (Windows) or max resident set size (Linux/macOS), per process, then the maximum.",
           "Memory needed by one worker.", _key("peak_process_memory_mb")),
    Column("estimated_peak_total_memory_mb", DERIVED, "megabytes (estimate)", "Estimated memory of all concurrent workers.",
           "Sum of the largest per-process peaks, as many as max_observed_concurrency. An upper-bound ESTIMATE: "
           "per-process peaks are not necessarily reached at the same moment.",
           "Use it to check the memory the server needs for this worker count.",
           _key("estimated_peak_total_memory_mb")),
    Column("resource_units_measured", MEASURED, "work units", "Work units that reported CPU and memory.",
           "Work units whose process delivered resource figures.",
           "If lower than resource_units_total the CPU/memory columns are based on a subset.",
           _key("resource_units_measured")),
    Column("resource_units_total", MEASURED, "work units", "Work units that ran.", "Work units started in this run.", "",
           _key("resource_units_total")),
    Column("rate_limit_detected", DERIVED, "YES/NO/UNKNOWN", "Whether the API rate-limited this configuration.",
           "YES if any HTTP 429, Retry-After, exhausted quota header, rate-limit wording in the tap log or "
           "rate-limit failure was seen. UNKNOWN if HTTP traffic could not be measured and nothing else showed it.",
           "YES at a worker count means that count is too aggressive for this API.", _key("rate_limit_encountered")),
    Column("same_data_as_baseline", DERIVED, "text", "Whether the extracted data matches the 1-worker run.",
           "Per-stream record counts compared with the baseline within the configured tolerance (default 2%).",
           "Anything other than 'Yes' or 'Baseline' means the speedup may not be like-for-like.",
           lambda row, ctx: _same_data(row) if _is_pool(row) else None),
    Column("safe_to_use", DERIVED, "YES/NO/INCONCLUSIVE/BASELINE", "Verdict of the safety checks for this worker count.",
           "All checks against the 1-worker run must pass: no extra failed streams, same data, no extra timeouts, "
           "429s recovered and below the allowed share.", "NO = do not use this worker count.",
           _key("worker_count_safe")),
    Column("recommended", DERIVED, "YES/NO", "Whether this is the recommended worker count.",
           "The smallest safe worker count that reaches at least 95% of the best speedup.",
           "Exactly one row is YES unless no safe parallel setup exists.", _recommended),
    Column("final_status", MEASURED, "SUCCESS / PARTIAL_SUCCESS / FAILED / NOT_RUN", "Outcome of the configuration.",
           "SUCCESS = every stream extracted; PARTIAL_SUCCESS = some streams failed; FAILED = none succeeded; "
           "NOT_RUN = skipped.", "Partial and failed runs are kept in the report, never dropped.", _status_code),
    Column("final_status_detail", MEASURED, "text", "Detailed status of the configuration.",
           "COMPLETED, COMPLETED_WITH_LIMIT (stopped at the record limit), PARTIAL, FAILED, TIMED_OUT or SKIPPED.", "",
           _key("benchmark_status")),
    Column("log_file", LABEL, "relative path", "Log of this configuration.",
           "File inside logs_<tap>/ (relative to the folder of this CSV).",
           "Contains start/end, per-worker progress, requests, throttling, retries, errors and the final status.",
           _log_file),
    Column("output_file", LABEL, "relative path", "Singer output of the sync run of this configuration.",
           "File inside output_<tap>/ (relative to the folder of this CSV): the merged stdout of all workers.",
           "One JSON message per line (SCHEMA, RECORD, STATE). Empty when the output was not merged (--no-merge).",
           _output_file),
]

CSV_COLUMN_NAMES = [c.name for c in COLUMNS]


def log_folder_name(tap_name: str) -> str:
    """``tap-jira`` -> ``logs_jira``."""
    short = tap_name[4:] if tap_name.startswith("tap-") else tap_name
    return "logs_" + short.replace("-", "_")


def output_folder_name(tap_name: str) -> str:
    """``tap-jira`` -> ``output_jira``."""
    return "output_" + log_folder_name(tap_name)[len("logs_"):]


def output_file_name(worker_count: int) -> str:
    return "workers_%d_output.jsonl" % worker_count


def _cell(value: Any) -> Any:
    if value is None or value == "":
        return ""
    if isinstance(value, float):
        return round(value, 3)
    return value


def _context(section: TapSection, has_logs: bool, has_output: bool) -> Dict[str, Any]:
    decision = section.decision
    return {"recommended": decision.recommended_workers if decision else 0, "has_logs": has_logs,
            "log_folder": log_folder_name(section.tap_name), "has_output": has_output,
            "output_folder": output_folder_name(section.tap_name)}


def csv_rows(section: TapSection, has_logs: bool = True, has_output: bool = True) -> List[Dict[str, Any]]:
    ctx = _context(section, has_logs, has_output)
    return [{c.name: _cell(c.get(row, ctx)) for c in COLUMNS} for row in section.rows]


def write_management_csv(path: str, section: TapSection, has_logs: bool = True, has_output: bool = True) -> int:
    """``parallelism_report.csv``: one row per worker configuration, plain machine-readable values."""
    rows = csv_rows(section, has_logs, has_output)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMN_NAMES, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def write_columns_doc(path: str) -> None:
    """``parallelism_report_columns.txt``: what every CSV column means."""
    lines = ["=" * WIDTH, "PARALLELISM REPORT - CSV COLUMN DICTIONARY".center(WIDTH), "=" * WIDTH, ""]
    lines += _wrap("This file explains every column of parallelism_report.csv (one row per worker configuration). "
                   "Source: 'Measured' = recorded directly while the benchmark ran; 'Derived' = calculated from other "
                   "columns; 'Configured' = a setting of the benchmark; 'Label' = an identifier.", WIDTH, "")
    lines += [""] + _wrap("UNAVAILABLE IS NOT ZERO: an empty cell means the value could not be measured or does not apply "
                          "(for example the tap's HTTP traffic is not instrumented, or CPU figures could not be read). "
                          "A measured zero is written as 0. Never treat an empty cell as 0.", WIDTH, "")
    lines += [""] + _wrap("Units are the same in every row: seconds for durations, milliseconds for response times, "
                          "megabytes (1 MB = 1,048,576 bytes) for memory, percent as plain numbers (50 = 50%), "
                          "timestamps in UTC (RFC 3339).", WIDTH, "") + [""]
    for column in COLUMNS:
        lines += ["-" * WIDTH, column.name, "-" * WIDTH]
        lines += _field("Meaning", column.meaning) + _field("Unit", column.unit)
        lines += _field("Source", column.kind) + _field("How collected", column.how)
        if column.interpret:
            lines += _field("How to read it", column.interpret)
        lines.append("")
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines))


def _field(label: str, text: str) -> List[str]:
    prefix = "  %-14s: " % label
    wrapped = _wrap(text, WIDTH, "")
    return [prefix + wrapped[0]] + [" " * len(prefix) + line for line in wrapped[1:]]


def copy_run_logs(tap_folder: str, section: TapSection) -> List[str]:
    """Copy the log of every worker configuration to ``<tap folder>/logs_<tap>/workers_<N>.log``."""
    target = os.path.join(tap_folder, log_folder_name(section.tap_name))
    copied: List[str] = []
    for row in section.rows:
        rel = row.get("log_file")
        source = os.path.join(FRAMEWORK_DIR, rel) if rel else ""
        if not _is_pool(row) or not source or not os.path.isfile(source):
            continue
        os.makedirs(target, exist_ok=True)
        name = "workers_%d.log" % row["worker_count"]
        shutil.copyfile(source, os.path.join(target, name))
        copied.append(name)
    return copied


def copy_run_outputs(tap_folder: str, section: TapSection) -> List[str]:
    """Copy the Singer output of every worker configuration to ``<tap folder>/output_<tap>/workers_<N>_output.jsonl``."""
    target = os.path.join(tap_folder, output_folder_name(section.tap_name))
    copied: List[str] = []
    for row in section.rows:
        rel = row.get("output_file")
        source = os.path.join(FRAMEWORK_DIR, rel) if rel else ""
        if not _is_pool(row) or not source or not os.path.isfile(source):
            continue
        os.makedirs(target, exist_ok=True)
        name = output_file_name(row["worker_count"])
        shutil.copyfile(source, os.path.join(target, name))
        copied.append(name)
    return copied


# ----------------------------------------------------------------------------- TXT sections

def _num(row: Dict[str, Any], key: str) -> Optional[float]:
    value = row.get(key)
    return value if isinstance(value, (int, float)) else None


def _status_text(row: Dict[str, Any]) -> str:
    return _STATUS_TEXT.get(row.get("extraction_status"), "Failed")


def _workers_text(workers: int) -> str:
    return "%d worker%s" % (workers, "" if workers == 1 else "s")


def _fastest(rows: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    candidates = [r for r in rows if _num(r, "execution_duration_seconds") is not None and r.get("extraction_status") == "SUCCESS"]
    return min(candidates, key=lambda r: r["execution_duration_seconds"]) if candidates else None


def _knee(rows: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Smallest worker count within 95% of the best speedup (where extra workers stop paying off)."""
    scored = [r for r in rows if _num(r, "speedup") is not None]
    if not scored:
        return None
    best = max(r["speedup"] for r in scored)
    return min((r for r in scored if r["speedup"] >= PLATEAU_SHARE * best), key=lambda r: int(r["worker_count"]))


def _slower_than_fewer(rows: Sequence[Dict[str, Any]], index: int) -> List[Dict[str, Any]]:
    """Runs with FEWER workers that were clearly (15%) faster than rows[index]: a sign of run-to-run variation."""
    row = rows[index]
    return [p for p in rows[:index] if int(p["worker_count"]) < int(row["worker_count"])
            and _num(p, "execution_duration_seconds") and _num(row, "execution_duration_seconds")
            and row["execution_duration_seconds"] > 1.15 * p["execution_duration_seconds"]]


def _inconsistent(rows: Sequence[Dict[str, Any]]) -> bool:
    return any(_slower_than_fewer(rows, i) for i in range(len(rows)))


def results_tables(section: TapSection, indent: str = "  ") -> List[str]:
    rows = pool_rows(section)
    performance = [[_fmt(r["worker_count"]), _fmt(r.get("execution_duration_seconds"), " s", 1),
                    _fmt(r.get("total_records")), _fmt(r.get("throughput_records_per_second"), "", 1),
                    "baseline" if r["worker_count"] == 1 else _fmt(r.get("speedup"), "x"),
                    "%s / %s" % (_fmt(r.get("failed_streams")), _fmt(r.get("total_streams"))),
                    "n/a", _status_text(r)] for r in rows]
    api = [[_fmt(r["worker_count"]), _fmt(r.get("api_request_count")), _fmt(r.get("http_429_count")),
            _fmt(r.get("throttling_count")), _fmt(r.get("retry_count")), _fmt(r.get("retry_delay_seconds"), " s", 1),
            _fmt(_error_count(r, {})), _fmt(r.get("cpu_seconds"), " s", 1),
            _fmt(r.get("estimated_peak_total_memory_mb"), " MB", 0)] for r in rows]
    lines = ["Table 1 - time, throughput and outcome:"]
    lines += render_table(["Workers", "Execution time", "Records", "Records/s", "Speed-up", "Failed streams", "Failed records",
                           "Status"], performance, indent)
    lines += ["", "Table 2 - API behaviour, errors and resources:"]
    lines += render_table(["Workers", "API requests", "HTTP 429", "Throttling", "Retries", "Retry delay", "Errors",
                           "CPU time", "Memory (est.)"], api, indent)
    return lines + ["", "n/a = not measurable. Failed records: Singer taps do not report rejected records, so this is never "
                    "measured (see failed streams). CPU/Memory: tap processes only; memory is an estimate of all concurrent "
                    "workers. Full set of metrics: parallelism_report.csv (explained in parallelism_report_columns.txt)."]


def _impact_lines(section: TapSection, rows: List[Dict[str, Any]]) -> List[str]:
    out: List[str] = []
    base = next((r for r in rows if int(r["worker_count"]) == 1), None)
    decision = section.decision
    lines: List[str] = []

    def add(title: str, bullets: Sequence[str]) -> None:
        lines.extend([title] + [line for text in bullets for line in _bullet(text)] + [""])

    # Execution time and throughput
    steps = []
    for previous, current in zip(rows, rows[1:]):
        a, b = _num(previous, "execution_duration_seconds"), _num(current, "execution_duration_seconds")
        if a and b is not None:
            steps.append("%d -> %d workers: %.1f s -> %.1f s (%+.0f%%)" % (
                int(previous["worker_count"]), int(current["worker_count"]), a, b, (b - a) / a * 100.0))
    bullets = []
    if steps:
        bullets.append("Execution time by step: " + "; ".join(steps) + ".")
    knee = _knee(rows)
    if knee is not None and base is not None and int(knee["worker_count"]) > 1:
        eff = knee.get("parallel_efficiency_percentage")
        eff_text = ""
        if eff is not None:
            eff_text = "; scaling efficiency %.0f%% (100%% = perfectly proportional)" % eff
            if eff > 105:
                eff_text += ", which is above what is physically possible: the 1-worker run was probably slowed down by API/network variation"
        bullets.append("Throughput grew from %s to %s records/s at %d workers (%.2fx)%s." % (
            _fmt(base.get("throughput_records_per_second"), "", 1), _fmt(knee.get("throughput_records_per_second"), "", 1),
            int(knee["worker_count"]), knee["speedup"], eff_text))
        beyond = [r for r in rows if int(r["worker_count"]) > int(knee["worker_count"]) and _num(r, "speedup") is not None]
        if beyond:
            bullets.append("DIMINISHING RETURNS: no tested count beyond %d workers is meaningfully faster (%s: %s). Extra workers "
                           "only add load." % (int(knee["worker_count"]), ", ".join(str(int(r["worker_count"])) for r in beyond),
                                               ", ".join("%.2fx" % r["speedup"] for r in beyond)))
        else:
            bullets.append("Speed was still improving at the highest tested count; a higher count may help.")
    elif base is not None and len(rows) > 1:
        bullets.append("No worker count was measurably faster than 1 worker.")
    longest, total = (base or {}).get("longest_unit_seconds"), (base or {}).get("total_stream_execution_seconds")
    scored = [r["speedup"] for r in rows if _num(r, "speedup") is not None]
    if longest and total and base and scored and 0.8 * (total / longest) <= max(scored) <= 1.05 * (total / longest):
        bullets.append("Parallelism ceiling: the slowest stream (%s) takes %.1f s of the %.1f s sequential work and cannot be "
                       "split, so no worker count can exceed about %.2fx." % (base.get("longest_unit_name"), longest, total,
                                                                          total / longest))
    for index, row in enumerate(rows):
        slower = _slower_than_fewer(rows, index)
        if slower:
            bullets.append("%d workers was slower than %d workers although it extracted the same data. More workers cannot make "
                           "the same work slower by themselves, so this points to API/network variation or contention "
                           "during that run: repeat the benchmark before drawing conclusions from differences of this size." % (
                               int(row["worker_count"]), int(min(slower, key=lambda p: p["execution_duration_seconds"])["worker_count"])))
            break
    capped = [r for r in rows if r.get("effective_workers") not in (None, "") and int(r["effective_workers"]) < int(r["worker_count"])]
    if capped:
        bullets.append("Counts above %d workers (%s) add no concurrency: there are only %d independent work units." % (
            int(capped[0]["effective_workers"]), ", ".join(str(int(r["worker_count"])) for r in capped),
            int(capped[0]["effective_workers"])))
    add("1. Execution time and throughput", bullets or ["Not enough runs to compare."])

    # Rate limiting and throttling
    limited = [r for r in rows if r.get("rate_limit_encountered") == "YES"]
    unknown = [r for r in rows if r.get("rate_limit_encountered") == "UNKNOWN"]
    if limited:
        first = limited[0]
        bullets = ["Rate limiting first appeared at %d workers (%s HTTP 429, %s throttle signals). Highest count without any "
                   "rate-limit signal: %s." % (int(first["worker_count"]), _fmt(first.get("http_429_count")),
                                               _fmt(first.get("throttling_count")),
                                               decision.max_workers_without_rate_limit if decision else "n/a")]
    elif unknown:
        bullets = ["Rate limiting could not be measured (HTTP traffic not instrumented); it cannot be ruled out."]
    else:
        bullets = ["No HTTP 429, Retry-After or quota signal at any tested worker count (up to %d)." % max(
            int(r["worker_count"]) for r in rows)]
    peak = max(rows, key=lambda r: requests_per_second(r) or 0.0)
    if requests_per_second(peak):
        bullets.append("API load rose from %.1f requests/s at %d worker(s) to %.1f requests/s at %d workers." % (
            requests_per_second(rows[0]) or 0.0, int(rows[0]["worker_count"]), requests_per_second(peak),
            int(peak["worker_count"])))
    slow = [r for r in rows if _num(r, "api_avg_response_ms") is not None and int(r["worker_count"]) > 1]
    if base is not None and _num(base, "api_avg_response_ms") and slow:
        worst = max(slow, key=lambda r: r["api_avg_response_ms"])
        if worst["api_avg_response_ms"] > base["api_avg_response_ms"]:
            bullets.append("Average API response time: %.0f ms at 1 worker, rising to %.0f ms at %d workers." % (
                base["api_avg_response_ms"], worst["api_avg_response_ms"], int(worst["worker_count"])))
        else:
            bullets.append("Average API response time did not rise with more workers (%.0f ms at 1 worker, at most %.0f ms "
                           "above 1)." % (base["api_avg_response_ms"], worst["api_avg_response_ms"]))
    add("2. Rate limiting and API throttling", bullets)

    # Retries
    measured = [r for r in rows if _num(r, "retry_count") is not None]
    if measured:
        total_retries = sum(r["retry_count"] for r in measured)
        delays = [(int(r["worker_count"]), r.get("retry_delay_seconds")) for r in measured]
        if total_retries:
            bullets = ["Retries: " + ", ".join("%d workers = %s" % (int(r["worker_count"]), r["retry_count"]) for r in measured)
                       + "; announced backoff delay: " + ", ".join("%d workers = %s s" % (w, _fmt(d, "", 1)) for w, d in delays)
                       + ". The tap recovered by itself unless a retry was given up (see Failure analysis)."]
        else:
            bullets = ["No retries were needed at any worker count."]
    else:
        bullets = ["Retries could not be measured (HTTP traffic not instrumented)."]
    add("3. Retries and backoff delays", bullets)

    # Failures
    failing = [r for r in rows if (r.get("failed_streams") or 0) or r.get("extraction_status") != "SUCCESS"]
    errors = [(int(r["worker_count"]), _error_count(r, {})) for r in rows if _error_count(r, {}) is not None]
    bullets = []
    if failing:
        bullets.append("Configurations with failures: " + "; ".join("%d workers = %s (%s failed streams)" % (
            int(r["worker_count"]), _status_text(r), _fmt(r.get("failed_streams"))) for r in failing) + ".")
    else:
        bullets.append("Every configuration extracted all streams successfully.")
    if errors:
        bullets.append("Errors (failed requests + stream errors): " + ", ".join("%d workers = %s" % kv for kv in errors) + ".")
        if base is not None and _error_count(base, {}) and all(count == _error_count(base, {}) for _w, count in errors):
            bullets.append("The same %s failed request(s) occur at every worker count, including the 1-worker run, so they are "
                           "not caused by parallelism (see errors.csv for the URLs and status codes)." % _error_count(base, {}))
    timeouts = [r for r in rows if (r.get("timeout_count") or 0)]
    if timeouts:
        bullets.append("Timeouts occurred at: " + ", ".join("%d workers (%s)" % (int(r["worker_count"]), r["timeout_count"])
                                                            for r in timeouts) + ".")
    add("4. Failures and errors", bullets)

    # Resources
    with_cpu = [r for r in rows if _num(r, "cpu_seconds") is not None]
    if with_cpu:
        bullets = ["CPU time used by the tap processes: " + ", ".join("%d workers = %.1f s (%s%% of one core)" % (
            int(r["worker_count"]), r["cpu_seconds"], _fmt(r.get("cpu_utilisation_percentage"), "", 0)) for r in with_cpu) + ".",
                   "Estimated peak memory of all workers: " + ", ".join("%d workers = %s MB" % (
                       int(r["worker_count"]), _fmt(r.get("estimated_peak_total_memory_mb"), "", 0)) for r in with_cpu)
                   + " (one worker needs about %s MB)." % _fmt(max(r["peak_process_memory_mb"] for r in with_cpu), "", 0)]
        busy = [r for r in rows if _num(r, "worker_utilisation_percentage") is not None]
        if busy:
            bullets.append("Worker utilisation (time spent extracting): " + ", ".join(
                "%d workers = %.0f%%" % (int(r["worker_count"]), r["worker_utilisation_percentage"]) for r in busy) + ".")
    else:
        bullets = ["CPU and memory could not be measured on this platform / for these runs."]
    add("5. Resource utilisation", bullets)

    # Stability
    statuses = [(int(r["worker_count"]), _status_text(r)) for r in rows]
    mismatches = [r for r in rows if str(r.get("records_match_baseline") or "").startswith("DIFF")]
    bullets = ["Outcome per configuration: " + ", ".join("%d workers = %s" % kv for kv in statuses) + "."]
    if mismatches:
        bullets.append("The extracted record counts differ from the 1-worker run at: " + ", ".join(
            str(int(r["worker_count"])) for r in mismatches) + " - compare those runs with caution.")
    else:
        bullets.append("Record counts match the 1-worker run, so the runs are comparable.")
    add("6. Overall sync stability", bullets)
    out.extend(lines)
    return out


def _recommendation_lines(section: TapSection, rows: List[Dict[str, Any]]) -> List[str]:
    decision = section.decision
    recommended = decision.recommended_workers if decision else 0
    fastest = _fastest(rows)
    base = next((r for r in rows if int(r["worker_count"]) == 1), None)
    best = next((r for r in rows if int(r["worker_count"]) == recommended), None)
    lines: List[str] = []

    def bullet(text: str) -> None:
        lines.extend(_bullet(text))

    if fastest is not None:
        lines.append("Best performing configuration (shortest time):")
        bullet("%s - %s." % (_workers_text(int(fastest["worker_count"])), _fmt(fastest.get("execution_duration_seconds"), " s", 1)))
    lines += ["", "Best balance of speed and reliability (RECOMMENDED):"]
    if recommended and best is not None:
        why = ["it passed every safety check against the 1-worker run",
               "it reaches at least 95%% of the best measured speed (%s%s)" % (
                   _fmt(best.get("execution_duration_seconds"), " s", 1),
                   ", %.2fx faster than 1 worker" % best["speedup"] if best.get("speedup") and recommended > 1 else "")]
        if best.get("rate_limit_encountered") == "NO":
            why.append("no rate limiting was seen")
        if _num(best, "estimated_peak_total_memory_mb") is not None:
            why.append("estimated memory is %.0f MB" % best["estimated_peak_total_memory_mb"])
        bullet("%s. Why: %s." % (_workers_text(recommended), "; ".join(why)))
        if fastest is not None and int(fastest["worker_count"]) != recommended:
            extra = (best["execution_duration_seconds"] / fastest["execution_duration_seconds"] - 1.0) * 100.0 \
                if fastest["execution_duration_seconds"] else 0.0
            bullet("The fastest run (%s) is only %.1f%% quicker but uses more workers, memory and API capacity, so it is not "
                   "recommended on speed alone." % (_workers_text(int(fastest["worker_count"])), max(0.0, extra)))
    else:
        bullet("Keep 1 worker. " + (" ".join(recommendation_lines(section)[1:2]) or "No safe, faster parallel setup was found."))

    lines += ["", "Is increasing the workers further beneficial?"]
    top = rows[-1] if rows else None
    if recommended and top is not None and int(top["worker_count"]) > recommended and _num(top, "speedup") is not None \
            and best is not None and _num(best, "speedup") is not None:
        bullet("No. %s gave %.2fx against %.2fx at %d workers: the extra workers only add load." % (
            _workers_text(int(top["worker_count"])), top["speedup"], best["speedup"], recommended))
    elif recommended and top is not None and int(top["worker_count"]) == recommended:
        bullet("Possibly: the recommended count is the highest tested, so speed may still improve. Test higher counts, "
               "watching HTTP 429 and failures.")
    else:
        bullet("Not shown by this benchmark.")
    if decision is not None and decision.max_workers_without_rate_limit:
        bullet("Maximum practical worker count: %d (highest tested count that ran without any rate-limit signal; counts above "
               "the number of independent streams add nothing)." % decision.max_workers_without_rate_limit)

    lines += ["", "Configurations to avoid:"]
    avoid = []
    for row in rows:
        workers = int(row["worker_count"])
        if workers == 1:
            continue
        reasons = []
        if row.get("worker_count_safe") in ("NO", "INCONCLUSIVE"):
            reasons.append("failed a safety check (%s)" % (row.get("worker_safety_notes") or "see report"))
        if row.get("rate_limit_encountered") == "YES":
            reasons.append("rate limiting (%s HTTP 429)" % _fmt(row.get("http_429_count")))
        if row.get("extraction_status") != "SUCCESS":
            reasons.append("run was %s" % _status_text(row).lower())
        if recommended and workers > recommended and best is not None and _num(row, "speedup") is not None \
                and _num(best, "speedup") is not None and row["speedup"] < PLATEAU_SHARE * best["speedup"] * 1.05:
            reasons.append("no gain over %d workers (%.2fx vs %.2fx) but more load" % (recommended, row["speedup"],
                                                                                    best["speedup"]))
        if row.get("effective_workers") not in (None, "") and int(row["effective_workers"]) < workers:
            reasons.append("only %d workers can be busy; the rest are idle" % int(row["effective_workers"]))
        if reasons:
            avoid.append("%s: %s." % (_workers_text(workers), "; ".join(reasons)))
    if avoid:
        for text in avoid:
            bullet(text)
    else:
        bullet("None: no tested configuration showed rate limiting, failures or a failed safety check.")
    if base is None:
        bullet("Note: no 1-worker baseline run is available, so no comparison could be made.")
    if _inconsistent(rows):
        lines += ["", "PROVISIONAL: the results are not consistent (a count with more workers was clearly slower than one with "
                  "fewer, although it extracted the same data). Run-to-run variation of the API/network is "
                  "larger than the differences between those counts, so the exact recommended number may change on a "
                  "re-run; what is robust is that parallel extraction is faster than 1 worker and that no rate limiting or "
                  "failures appeared. Repeat the benchmark and compare before fixing the production setting."]
    lines += ["", "Caveat: each worker count was run once; timings vary with API load. Repeat the benchmark before relying on "
              "differences of a few percent."]
    return lines


def management_lines(section: TapSection, meta: Dict[str, Any]) -> List[str]:
    """Executive summary, results table, impact analysis and recommendation (top of parallelism_report.txt)."""
    info = tap_summary(section)
    rows = pool_rows(section)
    decision = section.decision
    lines = _heading("1. EXECUTIVE SUMMARY")
    if section.skipped or decision is None or not rows:
        lines += _wrap("The tap was NOT benchmarked: " + (" ".join(section.skip_reasons) or info["headline"])) + [""]
        return lines
    base = next((r for r in rows if int(r["worker_count"]) == 1), None)
    recommended = info["recommended"]
    scope = section.scope
    if scope.is_default:
        covered = "all %d selected stream(s) of the catalog together" % (base.get("total_streams") if base else section.selected_streams)
    elif scope.mode == "stream_by_stream":
        covered = "the single stream '%s' alone (plus the child streams it emits)" % scope.name
    else:
        covered = "%s: %s" % ("the explicit stream list" if scope.name == "custom" else "all selected streams",
                              ", ".join(section.custom_streams) if section.custom_streams else "all selected streams")
    lines += ["  What was benchmarked  : stream-level parallelism of %s (the unmodified tap)" % section.tap_name,
              "  Execution             : %s mode, %s%s" % (
                  scope.mode, covered, ", iteration %d of %d" % (scope.iteration, scope.iterations_total)
                  if scope.iterations_total > 1 else ""),
              "  Dataset               : %d stream(s)%s; record limit: %s%s" % (
                  base.get("total_streams") if base else section.selected_streams,
                  " (%d not selected in the catalog)" % section.excluded_streams if section.excluded_streams else "",
                  section.record_limit_text,
                  "; %s records per run" % _fmt(base.get("total_records")) if base and base.get("total_records") is not None else ""),
              "  Worker counts tested  : %s" % ", ".join(str(int(r["worker_count"])) for r in rows),
              "  Run                   : %s (started %s)" % (meta.get("run_id"), meta.get("started")), ""]
    lines += ["  Overall finding:"] + _wrap(info["headline"], WIDTH, "    ") + [""]
    lines.append("  RECOMMENDED WORKER COUNT: %s" % ("n/a - single work unit, 1 worker is enough" if decision.can_parallel == "N/A"
                                                    else recommended if recommended else "1 (no safe parallel setup found)"))
    fastest = _fastest(rows)
    if fastest is not None:
        lines.append("  Fastest configuration   : %s (%s)" % (_workers_text(int(fastest["worker_count"])),
                                                              _fmt(fastest.get("execution_duration_seconds"), " s", 1)))
    lines += ["", "  Key observations:"]
    if decision.can_parallel == "N/A":
        for text in ("Single work unit: no worker count above 1 can be busy, so parallelism is not assessed in this execution "
                     "(see the full-catalog execution / consolidated_report.txt for the worker-count comparison).",
                     "Time of this stream: %s at 1 worker (%s)." % (_fmt(base.get("execution_duration_seconds") if base else None,
                                                                          " s", 1), _STATUS_TEXT.get(
                         (base or {}).get("extraction_status"), "n/a")),
                     "No rate limiting (HTTP 429) was observed." if not any(
                         r.get("rate_limit_encountered") == "YES" for r in rows)
                     else "Rate limiting WAS observed in at least one run - see the table below."):
            lines += _bullet(text)
        lines += [""] + _heading("2. BENCHMARK RESULTS TABLE") + results_tables(section) + [""]
        return lines
    knee = _knee(rows)
    observations = []
    if knee is not None and int(knee["worker_count"]) > 1:
        observations.append("Best speed at %d workers (%.2fx faster than 1 worker)%s." % (
            int(knee["worker_count"]), knee["speedup"],
            "; no tested count above it is faster" if any(int(r["worker_count"]) > int(knee["worker_count"]) for r in rows)
            else ""))
    limited = [r for r in rows if r.get("rate_limit_encountered") == "YES"]
    observations.append("Rate limiting was seen at %s workers." % ", ".join(str(int(r["worker_count"])) for r in limited)
                        if limited else "No rate limiting (HTTP 429) was observed.")
    failing = [r for r in rows if r.get("extraction_status") != "SUCCESS"]
    observations.append("Runs that did not fully succeed: " + ", ".join(
        "%d workers (%s)" % (int(r["worker_count"]), _status_text(r)) for r in failing) + "."
        if failing else "All configurations completed successfully.")
    memory = [r for r in rows if _num(r, "estimated_peak_total_memory_mb") is not None]
    if _inconsistent(rows):
        observations.append("PROVISIONAL: timings were inconsistent between runs (a higher worker count was slower than a "
                            "lower one), so the exact recommended number may change on a re-run; see the Recommendation.")
    if memory:
        observations.append("Estimated memory: %.0f MB at 1 worker up to %.0f MB at %d workers." % (
            memory[0]["estimated_peak_total_memory_mb"], memory[-1]["estimated_peak_total_memory_mb"],
            int(memory[-1]["worker_count"])))
    for text in observations:
        lines += _bullet(text)
    lines.append("")
    lines += _heading("2. BENCHMARK RESULTS TABLE") + results_tables(section) + [""]
    lines += _heading("3. IMPACT ANALYSIS (how the worker count changed the results)") + _impact_lines(section, rows)
    lines += _heading("4. RECOMMENDATION") + _recommendation_lines(section, rows) + [""]
    return lines


def final_summary(section: TapSection, tap_folder: str) -> List[str]:
    """Concise console summary printed at the end of the run."""
    info = tap_summary(section)
    rows = pool_rows(section)
    lines = ["", "=" * 70, "BENCHMARK SUMMARY: %s" % section.label, "=" * 70]
    if section.skipped or not rows:
        lines.append("Not benchmarked: " + "; ".join(section.skip_reasons or ["see the report"]))
    else:
        recommended = info["recommended"]
        lines.append("Worker counts tested : %s" % ", ".join(str(int(r["worker_count"])) for r in rows))
        for row in rows:
            lines.append("  %2d workers: %8s  %8s rec/s  429=%s  retries=%s  %s%s" % (
                int(row["worker_count"]), _fmt(row.get("execution_duration_seconds"), " s", 1),
                _fmt(row.get("throughput_records_per_second"), "", 1), _fmt(row.get("http_429_count")),
                _fmt(row.get("retry_count")), _status_text(row), "   <- recommended" if int(row["worker_count"]) == recommended else ""))
        lines.append("RECOMMENDED WORKERS  : %s" % (recommended or "1 (no safe parallel setup found)"))
        lines.append(info["headline"])
    lines += ["Reports and logs     : " + tap_folder,
              "  parallelism_report.txt | parallelism_report.csv | %s | %s/ | %s/" % (
                  COLUMNS_DOC, log_folder_name(section.tap_name), output_folder_name(section.tap_name)),
              "=" * 70]
    return lines
