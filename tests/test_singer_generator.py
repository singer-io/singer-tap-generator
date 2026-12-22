import json
import subprocess
import sys
from pathlib import Path

import pytest

from singer_generator import SingerTapGenerator

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_CONFIG = ROOT / "sample_config.json"

# Shares no stream name or credential key with the sample config.
OTHER_CONFIG = {
    "tap_name": "Acme",
    "required_config_keys": ["api_key", "start_date"],
    "auth_header_key": "X-Api-Key",
    "auth_config_key": "api_key",
    "base_url": "https://api.example.com",
    "streams": [
        {
            "name": "users",
            "key_properties": ["id"],
            "replication_method": "FULL_TABLE",
            "path": "users",
        }
    ],
    "tap_tester_creds": {"api_key": "TAP_ACME_API_KEY"},
    "third_party_dependencies": ["singer-python==5.12.1", "requests==2.31.0"],
}


@pytest.fixture(params=["sample", "other"])
def tap_dir(request, tmp_path):
    config_path = SAMPLE_CONFIG
    if request.param == "other":
        config_path = tmp_path / "config.json"
        config_path.write_text(json.dumps(OTHER_CONFIG))
    generator = SingerTapGenerator(str(config_path))
    generator.generate_connector(str(tmp_path))
    return Path(generator.project_dir)


def test_generated_unit_tests_pass(tap_dir):
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/unittests"],
        cwd=tap_dir,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "name",
    [
        "CLAUDE.md",
        ".github/pull_request_template.md",
        ".github/copilot-instructions.md",
    ],
)
def test_static_markdown_is_copied_unchanged(tap_dir, name):
    assert (tap_dir / name).read_text() == (ROOT / "templates" / name).read_text()


def test_agents_file_is_rendered_with_its_headings(tap_dir):
    text = (tap_dir / "AGENTS.md").read_text()
    module = tap_dir.name.replace("-", "_")
    assert text.startswith(f"# Agent Instructions for {tap_dir.name}\n")
    assert "\n## Choosing tests\n" in text
    assert f'source_paths = ["{module}"]' in text
    assert "{{" not in text


def test_test_tools_are_dev_dependencies(tap_dir):
    setup = (tap_dir / "setup.py").read_text()
    runtime, dev = setup.split("extras_require")
    for tool in ("coverage", "hypothesis", "parameterized", "pytest"):
        assert f'"{tool}"' in dev
        assert f'"{tool}"' not in runtime


def test_sample_config_defines_every_child_stream():
    streams = json.loads(SAMPLE_CONFIG.read_text())["streams"]
    children = {child for stream in streams for child in stream.get("children", [])}
    assert children <= {stream["name"] for stream in streams}
