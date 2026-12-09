# Singer Tap Parallelism Benchmark

Find out, **for any Singer tap**, whether its streams can be extracted in parallel, how much faster that is,
and how many workers you can use before rate limits or errors appear.

It only **measures**. It never changes a tap (no tap code, config, catalog, command or output file is written).

> **Configuring a tap or the benchmark? → [`configs/config_guide.txt`](configs/config_guide.txt).** It starts with step-by-step run instructions and then explains
> every field of `configs/tap_registry.json` and `configs/benchmark_config.json` (meaning, mandatory/optional, accepted values, impact, example).
> This README explains what the framework does, how to run it and how to read the results, and does not repeat the field reference.

**Contents:** [Quick start](#quick-start) · [Execution modes](#execution-modes-and-stream-selection) · [Set the number of workers](#how-to-set-the-number-of-workers) · [How it works](#how-it-works) · [Main components](#main-components) · [Setup](#setup) · [Configure](#configure) ·
[Run](#run) · [Read the results](#read-the-results) · [Troubleshooting](#troubleshooting) · [Add a tap](#add-a-new-tap) · [Limitations](#limitations)

---

## Quick start

```bash
cd parallelism-benchmark

python benchmark.py --list-taps                            # taps known to the registry
python benchmark.py --dry-run --tap jira                   # 1. check everything (incl. readiness probe), run nothing
python benchmark.py --tap jira                             # 2. ONE COMMAND: benchmark Jira with the configured worker counts
python benchmark.py --tap jira --workers 1 2 4 6 8 10      #    ... or choose the worker counts on the command line
python benchmark.py --tap jira --execution-mode stream_by_stream   #    every stream benchmarked on its own (own folder each)
python benchmark.py --tap jira --streams projects users    #    only these streams
python benchmark.py                                        # 3. benchmark every enabled tap (see configs/benchmark_config.json)
```

`--tap jira` is the short form of `--taps tap-jira` (any registered tap: `--tap chargify`, `--tap oracle-fusion`, …; registry names and aliases work too). The command
runs every worker count, collects the metrics, writes the logs and the reports, and prints the recommended worker count at the end.
Separate per-tap settings live in `configs/config_tap_<name>/benchmark_config.json` (`python benchmark.py --config configs/config_tap_jira/benchmark_config.json --tap jira`).

Then open the **tap folder printed at the end** (`results/<run>/<tap>/`; `results/latest.json` points to the newest run). It contains the
management deliverables: **`parallelism_report.txt`** (executive summary, comparison table, impact analysis, recommendation),
**`parallelism_report.csv`** (all metrics, one row per worker count), **`parallelism_report_columns.txt`** (what every CSV column means)
and **`logs_<tap>/workers_<N>.log`** (one log per worker configuration, e.g. `logs_jira/workers_4.log`) and
**`output_<tap>/workers_<N>_output.jsonl`** (the Singer output of that configuration's sync run, e.g. `output_jira/workers_4_output.jsonl`).
When a session has several executions (stream-by-stream, explicit streams, iterations) each one has its own folder, and
**`results/<run>/consolidated_report.txt` / `.csv`** compare all of them – see [Execution modes](#execution-modes-and-stream-selection).

---

## Execution modes and stream selection

By default (`execution_mode: "full_catalog"`) every selected stream of the catalog runs together for each worker count – exactly as in earlier versions.
Three settings change *what* is executed; each can be set in the config file or on the command line (CLI wins):

| Setting / option | Values | Effect |
|---|---|---|
| `execution_mode` / `--execution-mode` | `full_catalog` (default) · `stream_by_stream` · `both` | `stream_by_stream`: the worker-count sweep runs against **one stream at a time** (a stream plus the child streams the tap emits through it), each in its own folder with its own logs, errors, stream results and reports. `both`: the full catalog first, then every stream alone. |
| `streams` (or `tap_streams`) / `--streams a b c` | list of stream ids; `[]` = all selected | Benchmark **only these streams** (also streams that are unselected in the tap's catalog; a child stream adds its parent). Works with every mode. Unknown names stop the tap before any API call. The tap's catalog file is never changed. |
| `iterations` / `--iterations N` | integer ≥ 1 (default 1) | Repeat every execution N times, each in its own `__iter<k>` folder; the consolidated report adds medians and a run-to-run variation table. |

Every execution gets a folder whose name says what it contains – plain `<tap>/` is the default (full catalog, all selected streams, one iteration):

```text
results/<run>/
├── tap-jira/                                        default: full catalog, all selected streams
├── tap-jira__full_catalog__custom/                  full catalog limited to the explicit stream list
├── tap-jira__stream_by_stream__users/               one stream (+ its child streams) on its own
├── tap-jira__stream_by_stream__users__iter2/        iteration 2 of it (only when iterations > 1)
├── consolidated_report.txt / .csv                   ALL executions of the session in one place
├── consolidated_stream_results.csv / consolidated_errors.csv
└── parallelism_report.txt / .csv, worker_comparison.csv, execution_summary.json, config_used.json
logs/tap-jira/<run>/[stream_by_stream__users/]workers_<N>.log      original logs, one folder per execution
```

> **Stream-by-stream measures the stream, not parallelism.** One stream is one work unit, so worker counts above 1 cannot run it faster (`effective_workers = 1`);
> the parallelism verdict of such an execution is **N/A** (never a misleading NO) and differences between worker counts are run-to-run variation.
> Use it for the time, errors and throttling of each stream on its own; use `full_catalog` (or `both`) to find the best worker count.
> Cost: every stream × every worker count × iterations – check with `--dry-run`, which lists the executions and the number of tap processes.

---

## How to set the number of workers

**Example: test `tap-chargify` with 1, 2, 4, 8 and 12 workers.**

### Way 1 – on the command line (simplest, nothing to edit)

```bash
python benchmark.py --tap chargify --workers 1 2 4 8 12
```

That is all. The framework runs the tap once per worker count and compares every run with the 1-worker run.

### Way 2 – in the configuration file

Open `configs/benchmark_config.json` (shipped with `[1, 2, 4, 6, 8, 10]`) and change `workers` (and, if you want only Chargify, `enabled_taps`):

```json
{
  "workers": [1, 2, 4, 8, 12],
  "enabled_taps": ["tap-chargify"]
}
```

Then run it with no options: `python benchmark.py`

> To keep the shipped file unchanged, copy it (for example to `configs/my_test.json`, or use the ready-made `configs/config_tap_<name>/benchmark_config.json`), edit the copy and run
> `python benchmark.py --config configs/my_test.json`.

### Rules to remember

| Rule | Detail |
|---|---|
| **1 is always included** | It is the baseline everything is compared with. `--workers 8` runs `1` and `8`. |
| **Order and duplicates do not matter** | `--workers 12 4 1 2 8 4` is the same as `--workers 1 2 4 8 12`. |
| **Command line beats the file** | The file says `[1, 2]` and you type `--workers 1 3 4` → `1 3 4` is used. |
| **Any whole number ≥ 1** | `0` or text is rejected with a clear message before anything runs. |
| **You cannot use more workers than the tap has streams** | Chargify has **11** streams, so `12` workers can only run 11 at once. The report says so (`effective_workers = 11`) and treats 12 as the same test as 11. |
| **Each worker is a separate Python process** | 12 workers = 12 processes at the same time. Make sure your machine and the API can take it. |

### What you get for Chargify (real run, 300 records per stream)

| Workers asked | Workers that really ran at once | Time | Speedup |
|---|---|---|---|
| 1 | 1 | 143 s | – |
| 2 | 2 | 69 s | 2.06× |
| **4** | **4** | **39 s** | **3.68×** ← recommended |
| 8 | 8 | 43 s | 3.33× |
| 12 | 11 (only 11 streams) | 43 s | 3.33× |

**How to read it:** going from 4 to 8 or 12 workers did **not** help. One stream, `transactions`, takes about 41 s on its own (the next ones, `statements` and `invoices`, take about 21 s), and the sequential total is about 143 s,
so the best possible speedup is roughly 143 ÷ 41 ≈ 3.5×. With 4 workers you are already there; extra workers just wait. No rate limit (HTTP 429) appeared at any count, so the report says
`max workers successfully tested = 11`, `max workers without rate limit = 11`, and **recommended = 4** (the smallest count that reaches the best speed).

### Good habits
- **Start small** (`--workers 1 2 4`), then add bigger counts only if the speedup is still growing.
- **Check the cost first:** `python benchmark.py --taps tap-chargify --workers 1 2 4 8 12 --dry-run` prints the plan (and warns when you ask for more workers than there are streams).
- **Keep it quick:** add `--record-limit 300` (stops each stream after 300 records) – Chargify with 1, 2, 4, 8, 12 workers takes about 6 minutes this way.
- If rate limits appear at a high count, the report shows the highest count **without** rate limits in `max_recommended_workers_without_rate_limit`.

---

## How it works

```
 selected streams of the tap's existing catalog
        |   a stream + its child streams = one "work unit"
        v
 queue of work units ──►  worker 1  runs  unit A  (its own tap process)
                     ──►  worker 2  runs  unit B  (its own tap process)
                     ──►  worker N  runs  unit C  (its own tap process)
```

- A **worker** runs one stream at a time. `--workers 1 2 3 4` runs the whole tap four times, with 1, 2, 3 and 4 workers.
- **1 worker is the baseline.** Every other run is compared with it (same streams, same record limits, same config).
- Each work unit runs the tap's **own command** in a **separate process**, so logins, HTTP sessions, state and output files are never shared.
  (Threads inside a tap are not safe: the taps keep config/client/state in shared objects.) It is **not** "the whole sync run N times": each stream is extracted once per run.
- Start and end times of every stream prove that streams really overlapped (`max_observed_concurrency`).
- A small launcher inside the tap's own Python records every HTTP status, retry and rate-limit header, plus the CPU time and peak memory of each tap process, and enforces record limits.

---

## Main components

| File | Role |
|---|---|
| `benchmark.py` | command-line entry point: plans the runs, executes every worker count, writes all reports |
| `config.py` | reads `benchmark_config.json` and the command line, validates them, resolves record limits and stream sampling |
| `tap_registry.py` | reads `tap_registry.json`, offline pre-flight checks of each tap, parses the tap's sync command |
| `catalog_utils.py`, `scopes.py`, `adapters.py` | split the selected streams into work units (a stream + its children), apply an explicit stream list; the execution scopes (full catalog / one stream / iteration) and their folder names; the process-isolation adapter |
| `probe.py`, `worker_support/worker_runner.py` | readiness probe; the launcher that runs the tap inside its own venv and records HTTP, retries, CPU and memory |
| `executor.py` | worker pool and per-process execution, timeouts, record-limit enforcement, run logs |
| `metrics.py`, `error_analyzer.py` | turn the measurements into run metrics; classify errors; hide secrets |
| `decision.py`, `insights.py` | safety checks against the 1-worker run and the worker recommendation; plain-language findings |
| `output_merger.py` | merges the per-stream Singer outputs and checks them |
| `report_generator.py`, `management_report.py`, `worker_reports.py`, `consolidated_report.py` | the TXT/CSV reports: tap report, management CSV and column dictionary, per-worker-count folders, and the session-wide consolidated report |
| `results_store.py`, `compare_runs.py` | result folders and `latest.json`; compare two runs |
| `configs/` | `tap_registry.json`, `benchmark_config.json`, `config_tap_<name>/benchmark_config.json`, `config_guide.txt` (see [`configs/config_guide.txt`](configs/config_guide.txt)) |
| `tests/` | unit and end-to-end tests with a fake tap and a local fake API (no external services) |

---

## Setup

**You need:** Python for the framework (tested on 3.12.9; standard library only, written to avoid newer syntax, but other versions are untested) and, for each tap, its own virtual environment at
`<tap-repo>/venv` with the tap installed (`pip install -e .`). Windows is tested; Linux/macOS code paths exist but are untested.

**Folder layout** – the framework sits **next to** the tap repositories:

```text
workspace/
├── tap-jira/                  (each has tmp/configs, tmp/commands, tmp/catalogs, venv/)
├── tap-oracle-fusion/
├── tap-sap-success-factors/
├── tap-activecampaign/
├── tap-chargify/
├── tap-salesforce/            (excluded: its configuration is invalid)
└── parallelism-benchmark/     <-- this folder; run every command from here
    ├── benchmark.py           run this
    ├── configs/config_guide.txt        run steps + reference of every configuration field
    ├── configs/benchmark_config.json   what to run (workers, taps, limits)
    ├── configs/config_tap_<name>/      ready-made benchmark_config.json per tap (use with --config)
    ├── configs/tap_registry.json       where each tap lives and how it is run
    ├── results/<date_time>/            one folder per run (never overwritten), with one sub-folder per tap
    ├── logs/<tap>/<run>/               raw logs
    └── tests/
```

Taps are found through `configs/tap_registry.json` (a relative `repo_path` is resolved from the folder that contains `parallelism-benchmark/`).

**Optional – test tooling only:** `python -m venv .venv`, activate it, `pip install -r requirements.txt`, then `python -m pytest tests -q` (~2½ min, no external services).

### What each tap needs (files are only read, never changed)

| File in the tap repo | Purpose |
|---|---|
| `tmp/configs/config.json` | the tap's own credentials/settings |
| `tmp/commands/sync_run_command.txt` | the sync command; the framework reads the program name and the `--config` / `--catalog` flags |
| `tmp/commands/discovery_run_command.txt` | only used when the tap has no catalog yet |
| `tmp/catalogs/catalog.json` | the existing catalog; streams with `"selected": true` are benchmarked |
| `venv/` | the tap's virtual environment |

Notes: **Oracle Fusion** – the existing catalog is the truth (14 of 43 streams selected; the rest are never run). **Chargify** – has no catalog, so it is discovered at run time
into `results/…/artifacts/` and all streams are selected. `tmp/configs/config_jira.json` is a Jira *ticketing* token, not a tap config – it is never passed to a tap and is only used to scrub secrets from logs.

---

## Configure

Two JSON files control everything. **Every field is explained in [`configs/config_guide.txt`](configs/config_guide.txt)** (meaning, mandatory/optional, accepted values, impact, example):

| File | Answers | Typical change |
|---|---|---|
| `configs/tap_registry.json` | *Where is each tap and how is it run?* (repo, config/catalog/command paths, catalog strategy, work-unit rules) | add a tap (see [Add a new tap](#add-a-new-tap)) |
| `configs/benchmark_config.json` (or your own file via `--config`) | *What to run?* One file, two sections: **`tap_specific`** on top (tap, explicit streams, record limits, stream sampling) and **`common`** below (execution mode, iterations, worker counts, output folders, logging, timeouts, thresholds) | switch tap = edit the top section only; change `workers`, add a record limit |

**Command-line options override the file.** Unknown keys are rejected, so a typo can't silently do nothing. Where each value came from (default / file / CLI) is stored in `execution_summary.json`.
Example of the shipped `benchmark_config.json` (abridged; the older flat layout without sections still works):

```json
{
  "tap_specific": {
    "enabled_taps": ["tap-jira", "tap-oracle-fusion", "tap-sap-success-factor", "tap-activecampaign", "tap-chargify"],
    "streams": [],
    "tap_record_limits": { "tap-oracle-fusion": 200 },
    "tap_max_streams":   { "tap-oracle-fusion": 8 }
  },
  "common": {
    "execution_mode": "full_catalog",
    "iterations": 1,
    "workers": [1, 2, 4, 6, 8, 10],
    "results_dir": "results", "logs_dir": "logs", "log_level": "INFO",
    "timeout_seconds": 1800, "schedule_order": "longest_first"
  }
}
```

### Record limits – keep slow taps short
`--record-limit 500` stops every stream after 500 records. A stream stopped this way is `COMPLETED_WITH_LIMIT` – **not a failure** – and the same limits apply to every worker count, so runs stay comparable.
The tap is stopped in the very write that emits the last allowed record, so **no further API page is requested** (`api_requests_after_limit` should be 0).
Config fields: `default_record_limit`, `tap_record_limits`, `stream_record_limits`; the order in which they and the CLI flags win is in `config_guide.txt` (section 3.2).

### Stream sampling – for taps that are expensive *per stream*
A record limit does not help when each stream costs a fixed time. **Oracle Fusion** is the example: every stream takes ~29 s (a server-side export job) whether it returns 2 or 14,000 records. For such taps benchmark only the first N streams:

```bash
python benchmark.py --tap oracle-fusion --max-streams 6               # first 6 work units, for every worker count
python benchmark.py --all-streams                                     # ignore the sample settings in the file
```
Config fields: `max_streams`, `tap_max_streams` (precedence in `config_guide.txt`, section 3.2).
Sampled runs are labelled **SAMPLED** in the report. Use at least as many work units as your largest worker count. The dry run prints the planned number of tap processes so you can see the cost first.

---

## Run

```bash
python benchmark.py --tap jira                               # one tap (short name, registry name or alias), worker counts from the config
python benchmark.py                                          # everything enabled in the config file
python benchmark.py --workers 1 2 3 4                        # choose worker counts (all enabled taps)
python benchmark.py --tap chargify --workers 1 2 4 8 12      # any list of counts, for one tap
python benchmark.py --tap activecampaign --workers 1 2 3
python benchmark.py --tap chargify --record-limit 300
python benchmark.py --tap oracle-fusion --workers 1 2 --record-limit 100 --max-streams 4
python benchmark.py --config configs\config_tap_jira\benchmark_config.json --tap jira   # settings file of one tap
python benchmark.py --tap jira --execution-mode stream_by_stream                       # every stream on its own
python benchmark.py --tap jira --execution-mode both --iterations 3                    # full catalog + every stream, 3 times
python benchmark.py --tap jira --streams projects users issues                         # explicit stream list
python benchmark.py --dry-run --tap jira --execution-mode stream_by_stream             # list the executions and their cost
python benchmark.py --dry-run                                # checks + plan, executes nothing
python benchmark.py --list-taps
python compare_runs.py --list                                # list finished runs
python compare_runs.py RUN_A latest --tap tap-jira           # compare two runs (ids or "latest")
```

Other options: `--execution-mode`, `--streams`, `--iterations`, `--timeout`, `--stream-timeout`, `--stop-on-failure`, `--stop-on-unstable`, `--schedule catalog`, `--native-baseline`,
`--skip-env-check`, `--results-dir`, `--logs-dir`, `--log-level`, `--run-id`, `--config`, `--registry`. Run `python benchmark.py --help` for all of them
(full list with the matching config fields: `config_guide.txt`, part 4).

Exit codes: `0` finished · `2` invalid configuration (nothing is created) · `130` interrupted (partial reports are still written).
A run folder is never reused or overwritten.

> **Do not install or upgrade a tap's virtualenv while a benchmark is running** – see [Troubleshooting](#troubleshooting).

---

## Read the results

```text
results/
├── latest.json                          points to the newest successful run
└── 2026-11-19_14-51-18/                 one folder per run
    ├── parallelism_report.txt           overview of the session: one verdict per execution (start here)
    ├── parallelism_report.csv           overview: one row per execution
    ├── consolidated_report.txt          ALL executions in one report (see below)
    ├── consolidated_report.csv          one row per execution and worker count (same columns as the tap CSV)
    ├── consolidated_stream_results.csv  one row per stream, worker count and execution
    ├── consolidated_errors.csv          every error / throttle event / failed stream of every execution
    ├── execution_summary.json           machine-readable summary and decisions
    ├── config_used.json                 the settings used for this run
    ├── worker_comparison.csv            plain-word comparison of every execution and worker count (friendly column names)
    ├── tap-chargify/                    ONE FOLDER PER EXECUTION (same layout for every execution; the default one is named after the tap)
    │   ├── parallelism_report.txt       management report: executive summary, results table, impact analysis, recommendation, details
    │   ├── parallelism_report.csv       every metric, one row per worker count, machine-readable (snake_case columns)
    │   ├── parallelism_report_columns.txt  what each CSV column means: unit, measured/derived, how calculated, how to read it
    │   ├── logs_chargify/               workers_1.log, workers_2.log, ... one log per worker configuration
    │   ├── output_chargify/             workers_1_output.jsonl, workers_2_output.jsonl, ... Singer output of each sync run
    │   ├── workers_<N>/                 report, streams and one log per individual worker of that configuration
    │   ├── parallelism_report_full.csv  every framework value (~75 technical columns, for scripts)
    │   ├── stream_level_results.csv     one row per stream and worker count
    │   ├── errors.csv                   every HTTP error, throttle signal and failed stream
    │   └── artifacts/                   merged Singer output, per-stream stderr and HTTP events
    ├── tap-jira/ ...
    ├── tap-jira__stream_by_stream__users/ ...   other executions: <tap>__<mode>__<scope>[__iter<k>]/ (see Execution modes)
    └── tap-oracle-fusion/ ...
logs/<tap>/<run>/workers_<N>.log         the original run logs (never overwritten: a new folder per run; other executions in a sub-folder)
```

Taps that were skipped (invalid configuration, broken environment) also get a folder, with a report that explains why.

### The consolidated report (`consolidated_report.txt`)
One report for the whole session – use it to compare executions without opening their folders:

| Section | What it shows |
|---|---|
| **1. SUMMARY** | executions, runs, successes/partials/failures; fastest worker count and the recommendation per tap and mode |
| **2. EXECUTIONS** | one line per execution: folder, mode, scope, iteration, worker counts, recommended count, fastest run, records, result |
| **3. COMPARISON BY WORKER COUNT** | time, records, records/s, speed-up, HTTP 429, throttling, retries, errors, failed streams per worker count (medians over iterations; stream-by-stream times are summed over all streams) |
| **4. FULL CATALOG VS INDIVIDUAL STREAMS** | (when both modes ran) the full-catalog time against the sum of all single-stream times at 1 worker |
| **5. INDIVIDUAL STREAM PERFORMANCE** | every stream's time by worker count, slowest first, alone and inside the full-catalog runs |
| **6. SUCCESS AND FAILURE** · **7. ERRORS** | every non-successful run with its failed streams; error/throttle events grouped by category, HTTP status and message |
| **8. PARALLELISM IMPACT** | whether and from which worker count rate limiting/throttling appeared; API request rate per worker count |
| **9. RUN-TO-RUN VARIATION** | (iterations > 1) fastest / median / slowest time and spread per worker count |

### The tap report (`<tap>/parallelism_report.txt`)
Read it top to bottom and stop whenever you have what you need:

| Section | What it tells you |
|---|---|
| **1. EXECUTIVE SUMMARY** | what was benchmarked (tap, streams, record limit, worker counts), the finding, the **recommended worker count**, the fastest count, key observations |
| **2. BENCHMARK RESULTS TABLE** | two tables, one row per worker count: time, records, records/s, speed-up, failed streams, status; API requests, HTTP 429, throttling, retries, retry delay, errors, CPU time, memory |
| **3. IMPACT ANALYSIS** | how more workers changed time and throughput (and where it plateaus), rate limiting, retries and backoff delay, failures, CPU/memory/worker utilisation, stability |
| **4. RECOMMENDATION** | the fastest configuration, the best balance of speed and reliability and why, whether more workers help, configurations to avoid |
| **DECISION DETAILS / WHAT WAS TESTED** | confidence, most workers that worked, most workers without rate limiting, documented API limit |
| **COMPARISON BY NUMBER OF WORKERS / INSIGHTS** | the earlier safety/risk tables and one plain sentence per run |
| **PROBLEMS FOUND** | failed streams and error/throttle events, or "None" |
| **TECHNICAL DETAILS** | the wide measurement tables, concurrency proof, decision reasons, notes (for engineers) |
| **HOW TO READ THIS REPORT / FILES** | glossary and a list of the files in the folder |

### The spreadsheet (`<tap>/parallelism_report.csv`) and its column dictionary
One row per worker configuration, all values numeric or timestamps (UTC, RFC 3339), no free text except labels. Every column is explained
in **`parallelism_report_columns.txt`** (meaning, unit, how it is collected or calculated, *Measured* / *Derived* / *Configured* / *Label*, how to read it).
The column list is defined once in `management_report.py` (`COLUMNS`), so the CSV and its documentation cannot drift apart. Main groups:

| Columns | Content |
|---|---|
| `tap_name`, `run_id`, `selection_mode`, `scope`, `iteration`, `results_folder`, `worker_count`, `effective_workers`, `start_time`, `end_time` | identity of the row (which execution and worker count it belongs to) |
| `execution_duration_seconds`, `speedup_vs_1_worker`, `time_saved_vs_1_worker_percent`, `parallel_efficiency_percent` | speed |
| `total_records`, `throughput_records_per_second`, `streams_*`, `records_in_failed_streams`, `failed_records` | volume and completeness |
| `api_requests_*`, `api_avg_response_ms`, `api_max_response_ms`, `http_429_count`, `throttling_events`, `retry_attempts`, `retry_delay_total_seconds`, `http_4xx/5xx_count`, `timeout_count`, `error_count` | API behaviour and reliability |
| `worker_utilisation_percent`, `worker_idle_seconds`, `cpu_time_seconds`, `cpu_utilisation_percent`, `peak_process_memory_mb`, `estimated_peak_total_memory_mb` | utilisation and resources |
| `rate_limit_detected`, `same_data_as_baseline`, `safe_to_use`, `recommended`, `final_status`, `log_file` | verdicts |

**An empty cell means "not measurable / not applicable" – never zero.** A measured zero is written as `0`. Notes on what is (not) measured:

* `failed_records` is always empty: Singer taps do not report rejected records. Use `streams_failed` and `records_in_failed_streams`.
* CPU and memory are read by the worker launcher from the operating system when each tap process ends (Windows: process times and peak working set; Linux/macOS: `getrusage`). Only the tap processes are included, not the benchmark tool; `estimated_peak_total_memory_mb` is an upper-bound estimate for all concurrent workers. If a process was killed (e.g. stopped at a record limit by the framework) it cannot report, and `resource_units_measured` is lower than `resource_units_total`.
* Retry counts and delays come from the `backoff` library used by the taps; a tap without it shows 0 retries even if it retries in its own code.
* `final_status`: `SUCCESS`, `PARTIAL_SUCCESS` (some streams failed – kept in the report), `FAILED`, `NOT_RUN`.

The friendly plain-word table (one row per tap and worker count, with the question-style columns such as `Can this tap run in parallel?`) is `worker_comparison.csv` in the run folder; the overview `parallelism_report.csv` in the run folder has one row per tap.
The framework's own technical column names (`can_parallel_extraction_be_done`, `worker_count_safe`, `speedup`, …) live in `<tap>/parallelism_report_full.csv`; the field descriptions below use those names.
A blank cell means "not measurable" – nothing is invented.

### Technical columns (`<tap>/parallelism_report_full.csv`)

| Column | Answers | Level |
|---|---|---|
| `can_parallel_extraction_be_done` | **Does it work in parallel?** `YES` = at least one parallel run passed every check; `N/A` = the execution has a single work unit (stream-by-stream), so it cannot be judged | tap |
| `max_workers_successfully_tested` | **How many workers worked?** most workers that really ran at once in a run that passed every check (never more than the tap has streams) | tap |
| `max_recommended_workers_without_rate_limit` | **How many workers without rate limits?** highest count with no rate-limit signal at it or below | tap |
| `worker_count` | workers you asked for in this run (`effective_workers` = how many could really run at once: never more than the tap's number of streams) | row |
| `rate_limit_encountered` | `YES` / `NO` / `UNKNOWN` (HTTP not measurable) / `N/A` | row |
| `extraction_status` | `SUCCESS` / `PARTIAL` / `FAILURE` / `SKIPPED` | row |
| `total_records`, `execution_duration_seconds` | records and wall-clock time of this run | row |

*Tap-level* values are the same on every row of a tap. After these come `recommended_worker_count` (best safe count; `0` = none, `1` = works but no gain),
`evaluation_status`, `worker_count_safe`, `speedup`, `improvement_percentage`, `sequential_duration_seconds`, record/stream counts, HTTP 429/4xx/5xx/retry/timeout counts, `error_summary` and more.
A blank cell means "not measurable" – nothing is invented.

### Can I trust a `NO`? → look at `evaluation_status`

| `evaluation_status` | Meaning |
|---|---|
| `CONCLUSIVE` | the result was measured; a `NO` really means parallel extraction failed the safety checks |
| `INCONCLUSIVE` | the sequential run failed (nothing to compare), or the only failures were network/auth/environment errors that concurrency did not cause → **fix and re-run** |
| `NOT_EVALUATED` | the tap was skipped or could not start → not a verdict at all |

### How the numbers are calculated
- `improvement % = (sequential − this run) / sequential × 100`, `speedup = sequential / this run`, `throughput = records / seconds`. Extraction time only. Speedup is left blank if the run did **different work** than the baseline (e.g. it failed streams) – a run that is faster because it failed isn't an improvement.
- A parallel worker count is **safe** when all of these hold against the 1-worker run:

| Check | Passes when |
|---|---|
| `streams_complete` | every stream that worked sequentially also worked |
| `concurrency_verified` | streams really overlapped (max concurrency ≥ min(workers, work units) and never above the configured workers) |
| `output_integrity` | merged Singer output is valid and its record count matches |
| `data_consistency` | per-stream record counts are not lower than the baseline (2% tolerance) |
| `no_added_timeouts` | no more timeouts than the baseline |
| `rate_limiting_recoverable` | no stream failed from throttling and 429s are below `max_429_ratio`. **An occasional 429 that the tap's own retries recovered does not make a tap NO.** |

- `recommended_worker_count`: among safe counts that never met a rate limit, the **smallest** one reaching ≥ 95% of the best speedup (not simply the fastest). Example: 1 and 2 workers clean, 3 throttled but recovered, 4 failed → `YES`, max OK = 3, max without rate limit = 2, recommended = 2.
- **Rate limit** means: HTTP 429, a `Retry-After` header on an error, an exhausted quota header, rate-limit wording in the tap's log, or a stream that failed because of throttling.
- **Timings come from single runs** and vary with API load. The report warns when a run's summed stream time differs more than 10% from the baseline – repeat before relying on exact numbers.

### Stream statuses
`COMPLETED` · `COMPLETED_WITH_LIMIT` (stopped on purpose at the record limit) · `FAILED` · `TIMED_OUT` · `SKIPPED`.

---

## Troubleshooting

| You see | What to do |
|---|---|
| `SKIPPED_ENVIRONMENT` – "tap cannot be started with its own virtualenv" | The tap's Python can't load the tap (`ModuleNotFoundError`, command not found, no `venv`). Run the `pip install -e` command printed in the message **inside the tap's venv**, check with `python benchmark.py --dry-run` (`environment: OK`), re-run. |
| `SKIPPED_ENVIRONMENT` – "stopped being runnable during the benchmark" | The venv changed mid-run. Results of that tap were discarded on purpose. Don't touch venvs while a benchmark runs; re-run. |
| `SKIPPED_INVALID_CONFIG` | Read the reason: missing config/command file, missing required key, empty catalog. Fix the **tap's** files, then `--dry-run`. |
| `NO` but `INCONCLUSIVE` / `NOT_EVALUATED` | Not a verdict. See `decision_summary` and the "REASONS FOR NO DECISIONS" part of the TXT report, fix, re-run. |
| Two reports for the same tap disagree | Compare `evaluation_status`, `benchmark_status`, the record limit / sample and `errors.csv` first. Typical causes: a broken environment, a failed baseline, different limits, API load. |
| A stream `FAILED` | See `errors.csv` (category, HTTP status, message) and the unit's `_unit_*_stderr.log`. If it fails at **every** worker count it is a tap/data problem, not a parallelism problem (the report says `CONSISTENT`). |
| `AUTH` errors | Check the credentials in the tap's `config.json`. |
| HTTP 429 / rate limiting | See `http_429_count`, `rate_limit_min_remaining`, `errors.csv`. Use fewer workers: each worker process has its own client-side limiter, so N workers send up to N× the request rate. |
| `TIMED_OUT` | Raise `--stream-timeout` / `--timeout`, lower the record limit, or sample with `--max-streams`. |
| No catalog / no selected streams | Run the tap's discovery command and select streams (`"selected": true`), or set `catalog_strategy: "discover_if_missing"` in the registry. |
| Record limit "not working" | `--dry-run` prints each stream's limit and where it came from. `--record-limit` overrides the file; finer CLI flags beat it. Check `limited_streams`, `stream_status`, `api_requests_after_limit`. Oracle's server job still runs before rows arrive. |
| `records_match_baseline` = `DIFF…` | Live data changed between runs, or a stream failed partly. Differences within 2% are ignored. |
| "results folder already exists" | Choose another `--run-id`; folders are never overwritten. |
| Missing Python packages | The framework needs none. For tests: `pip install -r requirements.txt`. A tap's `ModuleNotFoundError` needs `pip install -e .` in the tap's venv. |

**Case study – why one Jira report said YES and another NO:** in the second folder the tap's venv was still being installed while the benchmark ran. The 1- and 2-worker runs failed on every stream with `No module named 'requests'`,
the 3- and 4-worker runs succeeded. The old logic turned the failed baseline into a hard `NO`. Now the environment is checked first, environment errors stop the run and discard the tap's results, and a failed baseline is `INCONCLUSIVE`.

---

## Add a new tap

Full walk-through with every field: [`configs/config_guide.txt`](configs/config_guide.txt) (part 1 for the steps, part 2 for the registry fields). In short:

1. Put the repository next to the others and create its `venv` (`pip install -e .` inside it).
2. Make sure it has `tmp/configs/config.json`, `tmp/commands/sync_run_command.txt` and (if it exists) a catalog with `"selected": true` streams.
3. Add an entry to `configs/tap_registry.json` (minimum: `repo_path`, `config_path`, `sync_command_path`, `catalog_path`; the rest is optional):
   ```json
   "tap-new": {
     "repo_path": "tap-new",
     "config_path": "tmp/configs/config.json",
     "sync_command_path": "tmp/commands/sync_run_command.txt",
     "discovery_command_path": "tmp/commands/discovery_run_command.txt",
     "catalog_path": "tmp/catalogs/catalog.json",
     "catalog_strategy": "preserve_existing",
     "required_config_keys": ["start_date"],
     "rate_limit_info": "UNKNOWN",
     "isolation_findings": ["what you learned from reading the tap's sync loop, client and rate limiter"]
   }
   ```
   Use `"catalog_strategy": "discover_if_missing"` when there is no catalog (as for Chargify).
4. Optionally add it to `enabled_taps` / give it a record limit in `benchmark_config.json`, or copy `configs/config_tap_jira/benchmark_config.json` to `configs/config_tap_new/` and edit it.
5. Check: `python benchmark.py --dry-run --tap new`. Run: `python benchmark.py --tap new --workers 1 2 3 --record-limit 200`.

Read the tap's code first: how it loops over streams, what is shared (client, session, state), whether a parent stream emits child streams, what its own rate limiter does – and write that into `isolation_findings`.
Per-tap behaviour is declared as data in the registry (`config_overrides`, `independent_streams`, `streams_per_task`, `stream_include` / `stream_exclude`, `python_path`, `extra_env`, …) – no code changes are needed; each field is explained in `config_guide.txt`.

Salesforce stays excluded until its configuration is fixed; then set `enabled: true`, `known_invalid_config: false`, `catalog_strategy: "discover_if_missing"`.

---

## Limitations

- **One run per configuration.** Results vary with API/network load; the report flags suspicious differences but does not repeat runs.
- **Process-per-stream overhead** (Python start, login) is paid by every run including the baseline, so speedups are fair relative to each other but differ from a hypothetical in-process implementation.
- **Rate limiters are per process.** The benchmark shows what happens with N independent workers, not with one shared limiter.
- **Record limits** truncate extraction (durations are then not full-sync times). A stream with exactly N records also counts as limited. Job-based extracts (Oracle BICC) still run their server job.
- A work unit that fails marks all its streams failed (a parent and its children, or a batch).
- Retries are counted from the `backoff` library only; only taps that use `requests` are fully instrumented.
- A `YES` is evidence on the tested data, not a guarantee.

**Ideas for later:** adaptive worker search, repeated runs with confidence intervals, trend analysis across runs, automatic stream-dependency detection, a shared-limiter adapter.

## Security
Passwords, tokens, private keys and authorization headers found in the tap configs (and `config_jira.json`) are removed from every log and report; sensitive URL query values are redacted; request headers and bodies are never stored.
The only credential copy the framework may create is the temporary working config (when `config_overrides` is used), deleted after the tap's runs. Keep `results/` and `logs/` out of version control (see `.gitignore`).
