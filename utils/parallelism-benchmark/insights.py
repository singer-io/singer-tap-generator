"""Plain-language insights and the worker recommendation text, derived only from measured report rows."""
from __future__ import annotations

from typing import Any, Dict, List, Optional


def pool_rows(section: Any) -> List[Dict[str, Any]]:
    rows = [r for r in section.rows if r.get("execution_mode") == "stream_pool" and r.get("worker_count") not in ("", None)]
    return sorted(rows, key=lambda r: int(r["worker_count"]))


def _secs(value: Any) -> str:
    return "n/a" if value in (None, "") else "%.1f s" % value


def _pct(part: Any, whole: Any) -> Optional[float]:
    return (part / whole * 100.0) if part is not None and whole else None


def request_share_429(row: Dict[str, Any]) -> Optional[float]:
    return _pct(row.get("http_429_count"), row.get("api_request_count"))


def requests_per_second(row: Dict[str, Any]) -> Optional[float]:
    requests, seconds = row.get("api_request_count"), row.get("execution_duration_seconds")
    return (requests / seconds) if requests is not None and seconds else None


def recommendation_lines(section: Any) -> List[str]:
    """Why this number of workers (or why none), in sentences a manager can quote."""
    decision = section.decision
    rows = pool_rows(section)
    if section.skipped or decision is None:
        return ["No recommendation: the tap was not benchmarked."]
    recommended = decision.recommended_workers
    if decision.can_parallel == "N/A":
        return ["Not applicable: this execution has a single work unit.",
                "Why: one stream cannot be split over several workers, so extra workers stay idle. Run the full-catalog mode "
                "(execution_mode: full_catalog) to find the best worker count for the whole tap."]
    base = next((r for r in rows if int(r["worker_count"]) == 1), None)
    best = next((r for r in rows if int(r["worker_count"]) == recommended), None)
    if decision.can_parallel == "YES" and recommended > 1 and best is not None and base is not None:
        lines = ["Set the tap to %d parallel workers." % recommended,
                 "Why: it is the smallest worker count that reaches at least 95%% of the best measured speed "
                 "(%.2fx faster: %s instead of %s), so the full gain is obtained with the least load on the API." % (
                     best.get("speedup") or 0.0, _secs(best.get("execution_duration_seconds")),
                     _secs(base.get("execution_duration_seconds")))]
        if decision.max_workers_without_rate_limit:
            lines.append("Upper bound: do not go above %d workers - it is the highest count tested without any rate-limit "
                         "signal." % decision.max_workers_without_rate_limit)
        else:
            lines.append("Caution: rate limiting was already seen at 1 worker, so the API may throttle at any count.")
        if decision.max_workers_successfully_tested > recommended:
            lines.append("Counts up to %d workers also passed every safety check, so there is headroom if load patterns "
                         "change." % decision.max_workers_successfully_tested)
        return lines
    if decision.can_parallel == "YES":
        return ["Keep 1 worker.", "Why: parallel extraction works technically, but no worker count was measurably faster."]
    if decision.evaluation_status == "CONCLUSIVE":
        return ["Keep 1 worker (sequential).", "Why: every parallel setup failed at least one safety check (see the safety "
                "checks of each worker count)."]
    return ["No recommendation yet.", "Why: the benchmark could not measure parallel behaviour (%s). Fix the cause and re-run." %
            (decision.reasons[-1] if decision.reasons else "see the report")]


def tap_insights(section: Any) -> List[str]:
    """Findings that explain the numbers: gains, diminishing returns, rate limits, errors, data consistency."""
    decision = section.decision
    rows = pool_rows(section)
    if not rows or decision is None:
        return []
    out: List[str] = []
    base = next((r for r in rows if int(r["worker_count"]) == 1), None)
    parallel = [r for r in rows if int(r["worker_count"]) > 1 and r.get("speedup") is not None]

    if base is not None and parallel:
        best = max(parallel, key=lambda r: r["speedup"])
        out.append("Improvement: the fastest run (%d workers) needed %s instead of %s with 1 worker - %.2fx faster, %s less "
                   "time." % (int(best["worker_count"]), _secs(best.get("execution_duration_seconds")),
                              _secs(base.get("execution_duration_seconds")), best["speedup"],
                              "%.1f%%" % best["improvement_percentage"] if best.get("improvement_percentage") is not None
                              else "n/a"))
        knee = min((r for r in parallel if r["speedup"] >= 0.95 * best["speedup"]), key=lambda r: int(r["worker_count"]))
        beyond = [r for r in parallel if int(r["worker_count"]) > int(knee["worker_count"])]
        if beyond:
            out.append("Diminishing returns: beyond %d workers there is no real gain (%s). Extra workers only add load on the "
                       "API." % (int(knee["worker_count"]), ", ".join(
                           "%d workers = %.2fx" % (int(r["worker_count"]), r["speedup"]) for r in beyond)))
        elif len(parallel) > 1:
            out.append("Scaling: speed was still rising at the highest tested count (%d workers); a higher count might be "
                       "faster." % int(knee["worker_count"]))
        efficiency = knee.get("parallel_efficiency_percentage")
        if efficiency is not None:
            out.append("Efficiency: at %d workers the work was spread over the workers with %.0f%% efficiency (100%% = "
                       "perfect scaling)." % (int(knee["worker_count"]), efficiency))
        longest, total = base.get("longest_unit_seconds"), base.get("total_stream_execution_seconds")
        if longest and total and 0.8 * (total / longest) <= best["speedup"] <= 1.05 * (total / longest):
            out.append("Bottleneck: the slowest stream (%s, %.1f s of %.1f s total) cannot be split, so it limits the speedup "
                       "to about %.2fx however many workers are used." % (base.get("longest_unit_name"), longest, total,
                                                                          total / longest))

    limited = [r for r in rows if r.get("rate_limit_encountered") == "YES"]
    unknown = [r for r in rows if r.get("rate_limit_encountered") == "UNKNOWN"]
    if limited:
        first = limited[0]
        share = request_share_429(first)
        out.append("Rate limits: first seen at %d workers (%s HTTP 429 responses%s). Highest count without any rate-limit "
                   "signal: %d." % (int(first["worker_count"]), first.get("http_429_count") or 0,
                                    (", %.1f%% of requests" % share) if share is not None else "",
                                    decision.max_workers_without_rate_limit))
    elif unknown:
        out.append("Rate limits: could not be measured for this tap (its HTTP traffic is not instrumented), so a rate limit "
                   "cannot be ruled out.")
    else:
        out.append("Rate limits: none seen - no HTTP 429, Retry-After or exhausted-quota signal at any tested worker count "
                   "(up to %d)." % max(int(r.get("effective_workers") or r["worker_count"]) for r in rows))

    peak = max(rows, key=lambda r: requests_per_second(r) or 0.0)
    if requests_per_second(peak):
        out.append("API load: request rate grew from %.1f requests/s at %s worker(s) to a peak of %.1f requests/s at %d "
                   "workers." % (requests_per_second(rows[0]) or 0.0, rows[0]["worker_count"], requests_per_second(peak),
                                 int(peak["worker_count"])))

    if base is not None:
        more_retries = [r for r in rows if (r.get("retry_count") or 0) > (base.get("retry_count") or 0)]
        if more_retries:
            out.append("Retries rose from %s at 1 worker to %s at %d workers (the tap recovered by itself)." % (
                base.get("retry_count") or 0, more_retries[-1].get("retry_count"), int(more_retries[-1]["worker_count"])))
        more_timeouts = [r for r in rows if (r.get("timeout_count") or 0) > (base.get("timeout_count") or 0)]
        if more_timeouts:
            out.append("Timeouts appeared at %s workers." % ", ".join(str(int(r["worker_count"])) for r in more_timeouts))

    failing = [r for r in rows if (r.get("failed_streams") or 0) > 0]
    if failing:
        out.append("Failures: streams failed at %s workers (see the Problems section for whether parallelism caused it)." %
                   ", ".join(str(int(r["worker_count"])) for r in failing))
    differing = [r for r in rows if str(r.get("records_match_baseline", "")).startswith("DIFF")]
    if differing:
        out.append("Data consistency: record counts differ from the 1-worker run at %s workers - live data changed or a "
                   "stream failed partly." % ", ".join(str(int(r["worker_count"])) for r in differing))
    elif len(rows) > 1 and not failing:
        out.append("Data consistency: every worker count extracted the same records as the 1-worker run.")

    capped = [r for r in rows if r.get("effective_workers") not in (None, "") and int(r["effective_workers"]) < int(r["worker_count"])]
    if capped:
        out.append("Limit of this test: the tap only has %d independent streams, so worker counts above that (%s) add no "
                   "extra concurrency." % (int(capped[0]["effective_workers"]), ", ".join(str(int(r["worker_count"])) for r in capped)))
    return out


def run_insights(row: Dict[str, Any], stream_results: List[Any], base_row: Optional[Dict[str, Any]]) -> List[str]:
    """Findings for ONE worker count: slowest stream, balance between workers, rate limiting."""
    out: List[str] = []
    timed = [s for s in stream_results if s.duration is not None]
    if timed:
        slowest = max(timed, key=lambda s: s.duration)
        total = sum(s.duration for s in timed)
        out.append("Slowest stream: %s took %.1f s (%.0f%% of the summed stream time %.1f s)." % (
            slowest.stream_name, slowest.duration, slowest.duration / total * 100 if total else 0.0, total))
    busy: Dict[Any, float] = {}
    for s in timed:
        busy[s.worker_id] = busy.get(s.worker_id, 0.0) + s.duration
    if len(busy) > 1:
        top, low = max(busy.values()), min(busy.values())
        out.append("Worker balance: the busiest worker spent %.1f s, the least busy %.1f s (%s)." % (
            top, low, "well balanced" if low >= 0.7 * top else "uneven: one long stream kept a worker busy while others waited"))
    if row.get("rate_limit_encountered") == "YES":
        share = request_share_429(row)
        out.append("Rate limiting: %s HTTP 429 responses%s; the tap retried (%s retries)." % (
            row.get("http_429_count") or 0, (" = %.1f%% of requests" % share) if share is not None else "",
            row.get("retry_count") or 0))
    elif row.get("rate_limit_encountered") == "NO":
        out.append("Rate limiting: none seen in this run.")
    rate = requests_per_second(row)
    if rate:
        out.append("API load: %s requests in %s, an average of %.1f requests/s." % (
            row.get("api_request_count"), _secs(row.get("execution_duration_seconds")), rate))
    if base_row is not None and row.get("speedup") is not None and int(row["worker_count"]) > 1:
        out.append("Compared with 1 worker: %.2fx faster (%s instead of %s)." % (
            row["speedup"], _secs(row.get("execution_duration_seconds")), _secs(base_row.get("execution_duration_seconds"))))
    return out
