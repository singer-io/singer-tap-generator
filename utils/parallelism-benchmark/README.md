# Singer Tap Parallelism Benchmark

Find out, **for any Singer tap**, whether its streams can be extracted in parallel, how much faster that is,
and how many workers you can use before rate limits or errors appear.

It only **measures**. It never changes a tap (no tap code, config, catalog, command or output file is written).

> **Benchmarking a new tap?** Copy the template [`configs/config_tap_sample/`](configs/config_tap_sample/) and follow [Set up a new tap](#set-up-a-new-tap).
> Every field of the configuration files is explained in the [Configuration reference](#configuration-reference).

**Contents:** [Quick start](#quick-start) · [Execution modes](#execution-modes-and-stream-selection) · [Set the number of workers](#how-to-set-the-number-of-workers) · [How it works](#how-it-works) · [Main components](#main-components) · [Setup](#setup) · [Configure](#configure) · [Run](#run) ·
[Read the results](#read-the-results) · [Troubleshooting](#troubleshooting) · [Set up a new tap](#set-up-a-new-tap) · [Configuration reference](#configuration-reference) · [Limitations](#limitations)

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
Per-tap settings live in `configs/config_tap_<name>/benchmark_config.json` (`python benchmark.py --config configs/config_tap_<name>/benchmark_config.json --tap <name>`); the repository ships only the template `configs/config_tap_sample/`.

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

> To keep the shipped file unchanged, copy it (for example to `configs/my_test.json`, or copy the template `configs/config_tap_sample/benchmark_config.json` to `configs/config_tap_<name>/`), edit the copy and run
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
| `configs/` | `tap_registry.json`, `benchmark_config.json`, `config_tap_sample/` (template to copy for a new tap), `config_tap_<name>/` (your own per-tap settings); see [Configuration reference](#configuration-reference) |
| `tests/` | unit and end-to-end tests with a fake tap and a local fake API (no external services) |

---

## Setup

**You need:** Python for the framework (tested on 3.12.9; standard library only, written to avoid newer syntax, but other versions are untested) and, for each tap, its own virtual environment inside the tap's repository with the tap installed. Windows is tested; Linux/macOS code paths exist but are untested.
Nothing has to be installed for the framework itself. Create the tap's environment once:

```bash
cd ../tap-sample
python -m venv venv
venv\Scripts\python.exe -m pip install -e .      # Linux/macOS: venv/bin/python -m pip install -e .
```

The framework looks for the tap's interpreter in this order: registry `python_path`, `venv\Scripts\python.exe`, `venv/bin/python`, `.venv\Scripts\python.exe`, `.venv/bin/python`.
The benchmark calls the **real API**, so the tap's config file must contain working credentials.

**Folder layout** – the framework sits **next to** the tap repositories:

```text
workspace/
├── tap-jira/                  (each tap repository has tmp/configs, tmp/commands, tmp/catalogs, venv/)
├── tap-chargify/
├── tap-sample/                (your tap: any repository with the same layout)
└── parallelism-benchmark/     <-- this folder; run every command from here
    ├── benchmark.py           run this
    ├── configs/benchmark_config.json   what to run (workers, taps, limits)
    ├── configs/config_tap_sample/      TEMPLATE for a new tap (benchmark_config.json + tap_registry.json); the only per-tap folder in the repository
    ├── configs/config_tap_<name>/      your own per-tap settings, copied from the template (use with --config)
    ├── configs/tap_registry.json       where each tap lives and how it is run
    ├── results/<date_time>/            one folder per run (never overwritten), with one sub-folder per tap
    ├── logs/<tap>/<run>/               raw logs
    └── tests/
```

Taps are found through `configs/tap_registry.json` (a relative `repo_path` is resolved from the folder that contains `parallelism-benchmark/`).

**Optional – test tooling only:** `python -m venv .venv`, activate it, `pip install -r requirements.txt`, then `python -m pytest tests -q` (~2½ min, no external services).

### What each tap needs (files are only read, never changed)

| File in the tap repo | Purpose | Required |
|---|---|---|
| `tmp/configs/config.json` | the tap's own credentials/settings (must contain every key listed in the registry's `required_config_keys`) | yes |
| `tmp/commands/sync_run_command.txt` | the sync command. The first non-empty line not starting with `#` is used; a `> file` redirect is ignored; it must contain a config flag (`--config`/`-c`) and a catalog flag (`--catalog`/`--properties`); the first word is the console script installed in the tap's venv. Example: `tap-sample --config ./tmp/configs/config.json --properties ./tmp/catalogs/catalog.json > ./tmp/outputs/output.json` | yes |
| `tmp/catalogs/catalog.json` | the existing catalog; streams with `"selected": true` are benchmarked | yes, unless the registry says `discover_if_missing` |
| `tmp/commands/discovery_run_command.txt` | e.g. `tap-sample --config ./tmp/configs/config.json --discover > ./tmp/catalogs/catalog.json`; only used for `discover_if_missing` | only then |
| `venv/` | the tap's virtual environment | yes |

The tap's state file is never passed: every stream starts from `start_date`.

Notes: **Oracle Fusion** – the existing catalog is the truth (14 of 43 streams selected; the rest are never run). **Chargify** – has no catalog, so it is discovered at run time
into `results/…/artifacts/` and all streams are selected. `tmp/configs/config_jira.json` is a Jira *ticketing* token, not a tap config – it is never passed to a tap and is only used to scrub secrets from logs.

---

## Configure

Two JSON files control everything. **Every field is explained in the [Configuration reference](#configuration-reference)** (meaning, mandatory/optional, accepted values, impact, example):

| File | Answers | Typical change |
|---|---|---|
| `configs/tap_registry.json` | *Where is each tap and how is it run?* (repo, config/catalog/command paths, catalog strategy, work-unit rules) | add a tap (see [Set up a new tap](#set-up-a-new-tap)) |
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
Config fields: `default_record_limit`, `tap_record_limits`, `stream_record_limits`; the order in which they and the CLI flags win is in the [Configuration reference](#limiting-the-cost-record-limits-and-stream-sampling).

### Stream sampling – for taps that are expensive *per stream*
A record limit does not help when each stream costs a fixed time. **Oracle Fusion** is the example: every stream takes ~29 s (a server-side export job) whether it returns 2 or 14,000 records. For such taps benchmark only the first N streams:

```bash
python benchmark.py --tap oracle-fusion --max-streams 6               # first 6 work units, for every worker count
python benchmark.py --all-streams                                     # ignore the sample settings in the file
```
Config fields: `max_streams`, `tap_max_streams` (precedence in the [Configuration reference](#limiting-the-cost-record-limits-and-stream-sampling)).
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
python benchmark.py --config configs\config_tap_<name>\benchmark_config.json --tap <name>   # settings file of one tap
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
(full list with the matching config fields: [Command-line options](#command-line-options)).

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

## Set up a new tap

The repository ships **one** template, [`configs/config_tap_sample/`](configs/config_tap_sample/), for a made-up tap called `tap-sample`. It contains:

| File | What it is |
|---|---|
| `configs/config_tap_sample/benchmark_config.json` | *What to run* for one tap: worker counts, record limits, timeouts. Every field has a one-line hint (`_<field>` keys are ignored by the framework). |
| `configs/config_tap_sample/tap_registry.json` | *Where the tap is and how it is run*: one registry entry showing every commonly used field. |

Per-tap folders for real taps (`configs/config_tap_jira/`, `configs/config_tap_chargify/`, ...) are **local only** and are not pushed (see `.gitignore`).
Create yours by copying the template. The shipped `configs/tap_registry.json` and `configs/benchmark_config.json` contain only the `tap-sample` example; add your own taps to them or keep your own copies and pass `--registry` / `--config`.

### Step by step

1. **Prepare the tap repository** next to the others: create its `venv` and install the tap (`pip install -e .`), then make sure it has `tmp/configs/config.json` (working credentials),
   `tmp/commands/sync_run_command.txt`, and a catalog `tmp/catalogs/catalog.json` with `"selected": true` streams (or a `tmp/commands/discovery_run_command.txt` and `catalog_strategy: "discover_if_missing"`). See [What each tap needs](#what-each-tap-needs-files-are-only-read-never-changed).
2. **Read the tap's code** (not required to run, but it makes the report meaningful): how `sync()` loops over streams, what is shared (client, session, state), which streams are children emitted by a parent, what the tap's own rate limiter does.
   Write what you find into `isolation_findings`.
3. **Register the tap** – add an entry to `configs/tap_registry.json` (inside `"taps"`). Copy the `tap-sample` entry from `configs/config_tap_sample/tap_registry.json` and change at least `repo_path` and `required_config_keys`. Minimum entry:
   ```json
   "tap-new": {
     "repo_path": "tap-new",
     "config_path": "tmp/configs/config.json",
     "sync_command_path": "tmp/commands/sync_run_command.txt",
     "catalog_path": "tmp/catalogs/catalog.json",
     "required_config_keys": ["start_date"]
   }
   ```
   Recommended extras: `discovery_command_path`, `catalog_strategy`, `rate_limit_info`, `isolation_findings`. All fields: [registry reference](#registry-fields-configstap_registryjson).
   This is the **only** file you must change.
4. **(Optional) Choose the benchmark settings** – copy `configs/config_tap_sample/benchmark_config.json` to `configs/config_tap_new/benchmark_config.json`, replace `tap-sample` with `tap-new`
   and set a record limit (`tap_record_limits`) or a stream sample (`tap_max_streams`) if the tap is slow. Alternatively add the tap to `enabled_taps` in `configs/benchmark_config.json`. All fields: [benchmark settings reference](#benchmark-settings-configsbenchmark_configjson).
5. **Check the setup without running anything:**
   ```bash
   python benchmark.py --list-taps
   python benchmark.py --dry-run --tap new
   ```
   Expected: `tap-new: READY`, `environment: OK ...`, the number of work units and the planned number of tap processes. Any problem is printed as `SKIPPED_INVALID_CONFIG` or `SKIPPED_ENVIRONMENT` with the reason - fix it and repeat.
   (For a tap with `discover_if_missing` and no catalog the dry run only says that discovery will run at benchmark time.)
6. **Run a cheap test, then the real analysis:**
   ```bash
   python benchmark.py --tap new --workers 1 2 --record-limit 100 --max-streams 4     # very cheap smoke test
   python benchmark.py --config configs/config_tap_new/benchmark_config.json --tap new   # your settings file
   ```
7. Open `results/<run_id>/tap-new/parallelism_report.txt` (section 1: the recommended worker count). See [Read the results](#read-the-results).

Per-tap behaviour is declared as data in the registry (`config_overrides`, `independent_streams`, `streams_per_task`, `stream_include` / `stream_exclude`, `python_path`, `extra_env`, ...) - no code changes are needed.

> **Cost.** The whole tap is extracted once per worker count, so `"workers": [1, 2, 4, 6, 8, 10]` means six full extractions; `stream_by_stream` repeats that for every stream, `both` adds the full catalog, and `iterations: 3` multiplies it all by three.
> Each worker is a separate Python process (N workers = up to N processes and up to N times the request rate of one process). Use record limits or stream sampling for slow taps, and check the plan with `--dry-run` first.

---

## Configuration reference

Everything below was checked against the code (`config.py`, `tap_registry.py`, `catalog_utils.py`, `scopes.py`, `benchmark.py`, `executor.py`, `decision.py`, `probe.py`, `consolidated_report.py`).
Legend: **[required]** must be present, **[optional]** has a default. Precedence everywhere: **command line > config file > built-in default.**

### Registry fields (`configs/tap_registry.json`)

```json
{
  "_comment": "ignored",
  "taps": {
    "<tap name>": { "...fields below...": "" },
    "<another tap>": {}
  }
}
```

- Only the `taps` object is read. A key starting with `_` inside a tap entry is ignored (use it for comments).
- An **unknown field name is an error** (`invalid registry entry for <tap>`) and stops the run before anything is executed - this protects against typos.
- Paths: `repo_path` is relative to the workspace folder (the parent of `parallelism-benchmark/`) unless absolute. **Every other path is relative to the tap's repository** (or absolute).
- `<tap name>` (the key): any string, by convention `tap-xxx`. It is what you pass to `--taps`, what appears in the reports, and the key in `enabled_taps`, `tap_record_limits`, `stream_record_limits` and `tap_max_streams` of `benchmark_config.json`.

#### Where the tap is and how to run it

| Field | Required | Meaning / controls | Values and impact | Example |
|---|---|---|---|---|
| `repo_path` | optional | Folder of the tap repository: working directory of every tap process, base for all other relative paths and for the venv lookup. | Relative (from the workspace folder) or absolute; default = the tap name. A missing folder -> `SKIPPED_INVALID_CONFIG` ("repository not found"). | `"tap-jira"` |
| `config_path` | **required** | The tap's own config file (credentials, `start_date`, ...). Passed to the tap in place of the `--config` path in the sync command; scanned for secrets to hide in logs; checked against `required_config_keys`. | Path to a JSON object file. Missing / invalid JSON / not an object -> `SKIPPED_INVALID_CONFIG`. | `"tmp/configs/config.json"` |
| `sync_command_path` | **required** | Text file holding the tap's normal sync command. The framework reads the console-script name and arguments, replaces the catalog path with a trimmed catalog per work unit and the config path with `config_path` (or the working copy), and starts the tap in the tap's venv. The tap's code is not changed. | First non-empty line not starting with `#`; `> file` redirections are dropped; it must contain `--config` (or `-c`) and `--catalog` (or `--properties`). | `"tmp/commands/sync_run_command.txt"` |
| `catalog_path` | **required** | The tap's existing catalog (discovery output with selected streams). Decides which streams are benchmarked: streams with `"selected": true` (in the stream's root metadata, or a top-level `selected`). Unselected streams are listed as "excluded" and never run. The file is only read; trimmed per-unit copies are written into `results/`. | Path to a catalog JSON file. Missing/unusable with `preserve_existing` -> `SKIPPED_INVALID_CONFIG`; with `discover_if_missing` a fresh discovery runs instead. A catalog with no selected streams -> `SKIPPED` ("no selected streams to benchmark"). | `"tmp/catalogs/catalog.json"` |
| `discovery_command_path` | optional (required with `discover_if_missing`) | Text file with the tap's discovery command. Used only when a discovery is needed. Its output goes to `results/<run>/<tap>/artifacts/_discovery_output.json`, **not** to the tap's catalog file. | Path to a text file. Missing when needed -> "catalog could not be prepared" -> `SKIPPED_INVALID_CONFIG`. | `"tmp/commands/discovery_run_command.txt"` |
| `catalog_strategy` | optional | What to do when there is no usable catalog. | `"preserve_existing"` (default): the existing catalog is the truth, its selection is kept; missing/unusable -> `SKIPPED_INVALID_CONFIG`. `"discover_if_missing"`: run the discovery command at benchmark time (one API call) and select **all** streams; an existing usable catalog is still used as is. | `"discover_if_missing"` (Chargify has no catalog) |
| `add_selected_script` | optional | The tap's own Python helper that marks all streams selected after a discovery. Only used after a discovery: the file must define `add_selected_to_catalog(path)` taking a `pathlib.Path`; if the file is absent, the framework itself sets `"selected": true` on every stream. | Path to a `.py` file. | `"tmp/scripts/add_selected.py"` |
| `adapter` | optional | How streams are executed concurrently. | `"process_isolation"` (default, the only one that exists): one OS process per work unit running the tap's own console script with a trimmed catalog; nothing is shared between processes. Any other value -> `SKIPPED_INVALID_CONFIG` ("unknown adapter"). | `"process_isolation"` |
| `entry_point` | optional | `module:function` to call instead of looking up the console script from the sync command. Used for the readiness check, discovery and every work unit. | e.g. `"tap_x:main"`. Leave out when the tap installs a console script (normal case). | `"tap_x:main"` |
| `python_path` | optional | Python interpreter to use for this tap. | Relative to the tap repository, or absolute. Default: `venv\Scripts\python.exe`, `venv/bin/python`, `.venv\Scripts\python.exe`, `.venv/bin/python` (first that exists). None found -> `SKIPPED_ENVIRONMENT`. | `".venv/Scripts/python.exe"` |
| `extra_env` | optional | Extra environment variables for the tap processes (readiness check, discovery, work units). | Object `{"NAME": "value"}` (string values). | `{"PYTHONPATH": "C:\\libs\\shared"}` |

#### Checks, enabling and identity

| Field | Required | Meaning / controls | Values and impact | Example |
|---|---|---|---|---|
| `enabled` | optional | Whether the tap may be benchmarked. | `true` (default) / `false`. `false` -> reported as `SKIPPED` ("tap disabled in registry") even if requested with `--taps`. | `false` |
| `known_invalid_config`, `skip_reason` | optional | Mark a tap whose configuration is known to be broken, and say why. | `known_invalid_config` true/false (default false); `skip_reason` free text. When true the tap is `SKIPPED_INVALID_CONFIG` with `skip_reason` shown in the report; nothing is executed. Set it back to false (and `enabled` to true) once fixed. | `"known_invalid_config": true, "skip_reason": "catalog is empty"` |
| `required_config_keys` | optional | Keys that must be present **and** non-empty in the tap's config file. | List of strings, default `[]`. A missing/empty key -> `SKIPPED_INVALID_CONFIG` ("config missing required keys: ..."), checked offline before any API call. Do not list keys the tap does not need. | `["api_key", "subdomain", "start_date"]` |
| `aliases` | optional | Other names accepted for this tap on the command line and in `benchmark_config.json`. | List of strings, default `[]`. (The short form `jira` for `tap-jira` needs no alias.) | `["tap-sap-success-factor"]` |
| `extra_secret_files` | optional | Additional JSON files whose secrets must be hidden from logs and reports. Values under keys that look secret (pass, secret, token, key, credential, assertion, signature, private) are removed from every log/report, in addition to the values from `config_path`. | List of paths (relative to the tap repository); missing files are ignored. | `["tmp/configs/config_extra.json"]` |

#### How streams are turned into work units

A **work unit** is what one worker runs in one process: a stream plus the child streams its extraction emits. The number of work units is the highest number of workers that can be busy at once.

| Field | Required | Meaning / controls | Values and impact | Example |
|---|---|---|---|---|
| `parent_metadata_keys` | optional | Catalog metadata keys that name a stream's parent. | List of strings, default `["parent-tap-stream-id", "parent-stream"]`. A stream whose root metadata has one of these keys stays in the same work unit as its parent (its records come from the parent's extraction). Change only if the tap uses another key. | `["parent-stream"]` |
| `independent_streams` | optional | Catalog child streams that the tap does **not** emit through the parent. | List of stream ids, default `[]`. These are scheduled as their own work unit instead of being attached to the parent. | `["email_activities"]` |
| `streams_per_task` | optional | How many streams one process runs one after the other. | Integer >= 1, default 1. > 1 saves process start-up time for taps where start-up is costly (SAP: 10). Only streams **without** a record limit are batched; a stream with a record limit always gets its own process. A batch counts as ONE work unit, so fewer workers can be busy at once. | `10` |
| `stream_include` / `stream_exclude` | optional | Restrict which selected streams are benchmarked. | Lists of stream ids, default `[]`. Include = only work units containing one of these streams; exclude = skip work units containing any of these. Skipped streams are reported as "not scheduled" (filtered) and the run is marked SAMPLED. | `["audit_log"]` |
| `config_overrides` | optional | Benchmark-only changes to the tap's config. The values are merged into a **temporary copy** of `config_path` (`results/.../artifacts/_config.json`) used by the work units; the copy is deleted after the tap's runs; the original is never touched. Discovery still uses the original file. | Object `{"key": value}`, default `{}`. | `{"bicc_force_full_sync": true}` |

#### Documentation fields (shown in the reports, no effect on execution)

| Field | Meaning | Example |
|---|---|---|
| `rate_limit_info` | The documented API rate limit. Free text, default `UNKNOWN` - keep it unless you know it. Headers the benchmark detects at run time are added in the report. | `"5 requests/second per account (vendor docs)"` |
| `isolation_findings` | What you learned reading the tap's code about sharing and parallel safety. List of sentences, shown in the technical details of the tap report. | `["sync() loops over selected streams sharing one client and one state dict.", "429 is retried with backoff (max_tries=5); there is no client-side limiter."]` |
| `notes` | Free text added to the notes of the tap report (cost warnings, special behaviour). | `"No catalog: discovered at benchmark time."` |
| `output_path` | Where the tap's own sync command writes its output (informational). Accepted but not used: benchmark output always goes to `results/`. | `"tmp/outputs/output.json"` |

#### What happens when something is wrong (status shown in the report)

| Status | When |
|---|---|
| `SKIPPED_INVALID_CONFIG` | repository/config/command/catalog missing or unusable, required config key missing, `known_invalid_config`, unknown adapter, discovery failed |
| `SKIPPED` | `enabled` is false, or the catalog has no selected streams |
| `SKIPPED_ENVIRONMENT` | no virtualenv Python, or the tap cannot be started with it (readiness probe, which makes no API call), or the environment broke during the run |

A skipped tap still gets a folder and a report that explains why. It is **not** a verdict about parallelism.

### Benchmark settings (`configs/benchmark_config.json`)

The default file is `configs/benchmark_config.json` (used when `--config` is not given; if it does not exist the built-in defaults are used). Use `--config <path>` for another file, for example one per tap
(`configs/config_tap_<name>/benchmark_config.json`, copied from `configs/config_tap_sample/`). A `--config` path that does not exist is an error.

One file, **two sections** (recommended layout; the older flat layout without sections still works):

```json
{
  "tap_specific": {
    "tap": "tap-sample",
    "streams": [],
    "tap_streams": {},
    "tap_record_limits": {},
    "stream_record_limits": {},
    "tap_max_streams": {}
  },
  "common": {
    "execution_mode": "full_catalog",
    "iterations": 1,
    "workers": [1, 2, 4, 6, 8, 10],
    "results_dir": "results",
    "logs_dir": "logs",
    "log_level": "INFO",
    "timeout_seconds": 1800
  }
}
```

- **Section A `tap_specific`** (top) holds what differs from tap to tap; **section B `common`** (below) holds what stays the same. The two sections are only a way to group keys: the keys of both (and any key outside them) are merged. A key given twice is an error.
- Switching to another tap normally means changing section A only (`tap`, limits). `tap` is a shorter spelling of `enabled_taps` (a name or a list of names).
- Every field is **optional**; missing fields use the default shown. An **unknown key is rejected** with a message listing the valid keys, so a typo cannot silently do nothing.
- Keys starting with `_` (e.g. `_comment`) are ignored, also inside the sections.
- Tap names used as keys (`tap_record_limits`, `stream_record_limits`, `tap_max_streams`, `tap_streams`) may be the registry name or an alias.
- Invalid values stop the run with exit code 2 before anything is created. Where each value came from (default / config-file / cli) is saved in `results/<run>/execution_summary.json` and `config_used.json`.

#### Which streams run, and how

| Field (CLI) | Default | Meaning and values | Example |
|---|---|---|---|
| `execution_mode` (`--execution-mode`) | `"full_catalog"` | How the streams of the catalog are executed. `full_catalog`: for every worker count N all selected streams run together. `stream_by_stream`: every selected stream is benchmarked **alone**, the whole worker-count sweep against only that stream, in its own folder with its own logs, errors, stream results and reports (a stream plus the child streams it emits is one unit). `both`: the full catalog first, then every stream alone (needed for the "full catalog vs individual streams" comparison). In `stream_by_stream` mode there is one work unit per execution, so worker counts above 1 cannot add concurrency and the verdict is `N/A`. | `"stream_by_stream"` |
| `streams` (`--streams a b c`) | `[]` (= all selected) | Explicit list of streams to benchmark; applies to every tap that runs. Exactly the listed streams are selected for this benchmark: a stream unselected in the tap's catalog is selected anyway, every other stream is not run. A listed child stream adds its parent. The tap's catalog file is never changed. An unknown name stops that tap (`SKIPPED_INVALID_CONFIG`, the message lists the catalog's streams) before any API call. Works with every execution mode. | `["projects", "users", "issues"]` |
| `tap_streams` | `{}` | The same per tap: `{"tap-name": ["stream", ...]}`. Wins over `streams` for that tap. | `{"tap-jira": ["projects", "users"]}` |
| `iterations` (`--iterations N`) | `1` | How many times every execution is repeated (integer >= 1). Each repetition is its own execution with its own folder (suffix `__iter<k>`) and logs; the consolidated report shows medians and a run-to-run variation table. Use it when timing is inconsistent (the report flags this as PROVISIONAL). | `3` |

#### What to run

| Field (CLI) | Default | Meaning and values | Example |
|---|---|---|---|
| `workers` (`--workers 1 2 4`) | `[1, 2, 3, 4]` | The worker counts to test; each count is one complete run of the tap. Non-empty list of integers >= 1; order and duplicates do not matter. **1 is always added** and always runs first (the baseline). Counts above the number of work units add no concurrency (the report says so). | `[1, 2, 4, 8]` |
| `enabled_taps` (`--taps` / `--tap`) | `[]` (= all taps of the registry) | Taps to benchmark when `--taps` is not given: names, aliases or short names. Registered taps that are not listed appear in the report as `SKIPPED` ("not enabled for this run"). A name that is not in the registry stops the run (exit code 2). | `["tap-jira"]` |

#### Limiting the cost (record limits and stream sampling)

| Field (CLI) | Default | Meaning and values | Example |
|---|---|---|---|
| `default_record_limit` / `record_limit` (`--record-limit N`, `--no-record-limit`) | `null` (unlimited) | Stop every stream of every tap after N records (integer >= 1 or null). A stream stopped this way is `COMPLETED_WITH_LIMIT` (not a failure). The tap process is stopped in the very write that emits the Nth record, so no further API page is requested. The same limits apply to every worker count so runs stay comparable; results are then not full-sync durations. Streams with a limit are never batched (`streams_per_task`). | `500` |
| `tap_record_limits` (`--tap-record-limit tap=N`) | `{}` | Record limit per tap: `{"tap-name": N}`. | `{"tap-chargify": 300}` |
| `stream_record_limits` (`--stream-record-limit tap:stream=N`) | `{}` | Record limit per stream: `{"tap-name": {"stream": N}}`. | `{"tap-jira": {"issues": 1000}}` |
| `max_streams` (`--max-streams N`, `--all-streams`) | `null` (all) | Benchmark only the **first N work units** of every tap (cheaper, marked SAMPLED). Use when each stream costs a fixed time regardless of its records (Oracle Fusion ~29 s per stream). The same first N units are used for every worker count; use at least as many units as your largest worker count. `--all-streams` ignores `max_streams` / `tap_max_streams` from the file. | `6` |
| `tap_max_streams` (`--tap-max-streams tap=N`) | `{}` | The same per tap. | `{"tap-oracle-fusion": 8}` |

Which **record limit** wins (highest first): `--stream-record-limit`, `--tap-record-limit`, `--record-limit` / `--no-record-limit`, `stream_record_limits`, `tap_record_limits`, `default_record_limit`, unlimited. `--dry-run` prints each stream's limit and where it came from.
Which **sample size** wins (highest first): `--tap-max-streams`, `--all-streams` / `--max-streams`, `tap_max_streams`, `max_streams`, all work units.

#### Time limits and failure handling

| Field (CLI) | Default | Meaning and values | Example |
|---|---|---|---|
| `timeout_seconds` (`--timeout`) | `1800` | Time budget of ONE worker-count run (all its work units); also the time limit of a discovery run. Integer >= 1. When used up, units not yet started are SKIPPED and the run is marked incomplete (PARTIAL / TIMED_OUT) and is not compared like-for-like. Keep it above the sequential duration (the 1-worker run is the slowest). | `3600` |
| `stream_timeout_seconds` (`--stream-timeout`) | `null` (= `timeout_seconds`) | Time limit of one work unit (one tap process). A process that runs longer is killed and the unit is TIMED_OUT; its streams count as failed. The limit applied is the smaller of this value and the time left in the run budget. | `900` |
| `continue_on_stream_failure` (`--stop-on-failure` sets false) | `true` | Keep scheduling other streams after one stream failed. `false` stops starting new streams after the first failure (the run is then incomplete). | `true` |
| `stop_on_unstable_run` (`--stop-on-unstable`) | `false` | Do not try higher worker counts after a run that had more failed streams than the baseline or any HTTP 429. Saves API calls, but higher counts then have no result. | `false` |
| `baseline_fail_fast` | `3` | Stop the 1-worker run if this many work units have finished and NONE succeeded (integer >= 1). Avoids repeating the same failure for every stream (wrong credentials, wrong environment); the verdict is then INCONCLUSIVE and the parallel counts are not run. | `3` |
| `check_environment` (`--skip-env-check`) | `true` | Run a readiness probe (can the tap's interpreter load the tap? no API call) before benchmarking. Must be a real boolean. `false` skips the probe; a broken environment is then found only while running. | `true` |

#### Output handling

| Field (CLI) | Default | Meaning and values |
|---|---|---|
| `merge_output` (`--no-merge`) | `true` | Merge the per-stream Singer outputs of a run into one file (`results/.../artifacts/workers_N/_output_workers_N.jsonl`) and check it is valid and consistent (part of the safety checks). |
| `keep_unit_outputs` (`--keep-unit-outputs`) | `false` | Keep the per-work-unit output files after a successful merge (they can be large). |
| `native_baseline` (`--native-baseline`) | `false` | Also run the tap's own unmodified single-process sync once, as an extra reference row (mode `native_sequential`). Adds one more full extraction; skipped (with a note) when any record limit applies. It aborts at the first failing stream, unlike the pool. |
| `log_level` (`--log-level`) | `"INFO"` | Level of the benchmark's run logs (`logs_<tap>/workers_N.log` and the console): `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `results_dir` / `logs_dir` (`--results-dir`, `--logs-dir`) | `<framework>/results`, `<framework>/logs` | Where run folders and raw logs are created. In the config file a relative path is relative to the `parallelism-benchmark` folder; on the command line it is relative to where you run it. |
| `registry_path` (`--registry`) | `<framework>/configs/tap_registry.json` | Which tap registry to read (useful for a registry that lists a single tap, such as `configs/config_tap_sample/tap_registry.json`). Relative to where you run the command. |

#### Scheduling and decision thresholds

| Field (CLI) | Default | Meaning and values |
|---|---|---|
| `schedule_order` (`--schedule catalog\|longest-first`) | `"longest_first"` | Order in which work units are handed to workers in parallel runs. `longest_first`: units that took longest in the 1-worker run start first, so one slow stream cannot start last and dominate the result. `catalog`: catalog order. The 1-worker run always uses catalog order. |
| `max_429_ratio` | `0.10` | Largest share (0 to 1) of a run's requests that may be HTTP 429 before the worker count is declared unsafe. An occasional 429 that the tap's own retries recovered does **not** make a count unsafe; more than this share, a stream that failed from throttling, or a retry that was given up does. |
| `record_tolerance_pct` | `2.0` | Allowed difference (percent, >= 0) between a run's per-stream record counts and the 1-worker run (live data changes between runs). The slack is `max(2 records, expected x pct / 100)`. A larger shortfall fails the data-consistency check (the count is then not "safe") and is shown as `DIFF` in "same data as baseline". |
| `recommendation_min_speedup` | `1.2` | Speedup (>= 1) below which a recommended count only gets a warning ("below the worthwhile-gain threshold"). Does not change which count is recommended. The recommendation rule is fixed: among safe counts that never met a rate limit, the **smallest** count that reaches at least 95% of the best speedup; if the best safe speedup is 1.05x or less, 1 worker is recommended. |

### Command-line options

`python benchmark.py --help` shows them too. Precedence: command line > config file > built-in default.

| Option | Sets |
|---|---|
| `--config PATH` | `benchmark_config.json` to use (default `configs/benchmark_config.json`) |
| `--registry PATH` | `tap_registry.json` to use (default `configs/tap_registry.json`) |
| `--workers N [N ...]` | worker counts (1 is always added) |
| `--taps` / `--tap NAME [...]` | taps to run (registry name, alias or short name) |
| `--execution-mode MODE` | `full_catalog` (default) \| `stream_by_stream` \| `both` |
| `--streams STREAM [...]` | explicit stream list (overrides `streams` / `tap_streams` of the file) |
| `--iterations N` | repeat every execution N times, each in its own folder |
| `--record-limit N` / `--no-record-limit` | uniform per-stream record limit (overrides all limits in the file) / ignore all record limits from the file |
| `--tap-record-limit TAP=N` | per-tap record limit (repeatable) |
| `--stream-record-limit TAP:STREAM=N` | per-stream record limit (repeatable, highest precedence) |
| `--timeout SECONDS` / `--stream-timeout SECONDS` | `timeout_seconds` / `stream_timeout_seconds` |
| `--stop-on-failure` / `--stop-on-unstable` | `continue_on_stream_failure = false` / `stop_on_unstable_run = true` |
| `--no-merge` / `--keep-unit-outputs` / `--native-baseline` | `merge_output = false` / `keep_unit_outputs = true` / `native_baseline = true` |
| `--max-streams N` / `--tap-max-streams TAP=N` / `--all-streams` | sample the first N work units of every tap / per tap (repeatable) / ignore the sample settings of the file |
| `--skip-env-check` | `check_environment = false` |
| `--results-dir PATH` / `--logs-dir PATH` / `--log-level LEVEL` | `results_dir` / `logs_dir` / `log_level` |
| `--schedule catalog\|longest-first` | `schedule_order` |
| `--dry-run` | validate, run the readiness probe, print the plan and cost; execute nothing |
| `--run-id ID` | name of the results folder (default: timestamp; an existing folder is never reused) |
| `--list-taps` | list the registry taps and exit |

Worked example - benchmark a new tap `tap-new` cheaply, then fully:

```bash
python benchmark.py --dry-run --tap new
python benchmark.py --tap new --workers 1 2 4 --record-limit 200
python benchmark.py --tap new --workers 1 2 4 6 8 10
```

Then open `results/<run_id>/tap-new/parallelism_report.txt` (section 1: the recommended worker count).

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
