# Agent Instructions for tap-{{ config.tap_name|lower }}

Keep customer data, credentials and internal hostnames out of code, tests and this file. Tap repos can be public.

## Commands

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'

# Unit tests
python -m pytest tests/unittests
```

The other files in `tests/` are integration tests. They need `tap_tester` and credentials for a test account.

## Choosing tests

- Write a Hypothesis property when the code follows a rule over many inputs: bookmarks and state, paging, date windows, schema and type conversion, parsers, validators.
- Write an example test for a single case, glue code and HTTP calls.
- Start a bug fix with a failing test. Make it a property if the bug broke a rule.
- Before adding another example, check that it catches a bug the existing tests miss. Do not add tests to raise coverage.
- Delete a test only when another test catches the same bugs. Say so in the PR.
- After changing logic, run mutation testing on that module. Kill each surviving mutant with a test, or say in the PR why it stays. CI does not run this.

For mutation testing, run `pip install mutmut` and put this in `pyproject.toml`. Set `only_mutate` to the module you changed:

```toml
[tool.mutmut]
source_paths = ["{{ tap_name }}"]
only_mutate = ["{{ tap_name }}/sync.py"]
pytest_add_cli_args_test_selection = ["tests/unittests"]
process_isolation = "forkserver"
```

```bash
mutmut run
mutmut results
```

`mutmut` needs all unit tests to pass first. Keep the `process_isolation` line: without it, Hypothesis tests fail on their second run in one process, and mutants count as killed when they are not. Do not commit this config or the `mutants/` folder.
