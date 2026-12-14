# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Unit tests for the SecOps CLI config commands."""

import argparse
import json

import pytest

from secops.cli.cli_client import build_parser, run
from secops.cli import constants
from secops.cli.utils import config_utils
from secops.cli.utils.common_args import add_time_range_args


@pytest.fixture
def isolated_config_dirs(tmp_path, monkeypatch):
    """Isolate global (~/.secops) and local (./.secops) config paths."""
    home_dir = tmp_path / "home"
    work_dir = tmp_path / "work"
    home_dir.mkdir()
    work_dir.mkdir()

    global_dir = home_dir / ".secops"
    global_file = global_dir / "config.json"
    local_dir = work_dir / ".secops"
    local_file = local_dir / "config.json"

    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.chdir(work_dir)

    for module in (constants, config_utils):
        monkeypatch.setattr(module, "CONFIG_DIR", global_dir, raising=False)
        monkeypatch.setattr(module, "CONFIG_FILE", global_file, raising=False)
        monkeypatch.setattr(
            module, "LOCAL_CONFIG_DIR", local_dir, raising=False
        )
        monkeypatch.setattr(
            module, "LOCAL_CONFIG_FILE", local_file, raising=False
        )

    return {
        "global_dir": global_dir,
        "global_file": global_file,
        "local_dir": local_dir,
        "local_file": local_file,
    }


def _run_cli(argv):
    """Parse CLI arguments and dispatch the command."""
    parser = build_parser()
    args = parser.parse_args(argv)
    run(args, parser)


def test_config_set_does_not_persist_local_config_defaults(
    isolated_config_dirs,
):
    """Setting one global key must not copy cwd-local config values."""
    local_dir = isolated_config_dirs["local_dir"]
    local_file = isolated_config_dirs["local_file"]
    global_file = isolated_config_dirs["global_file"]

    local_dir.mkdir()
    local_file.write_text(
        json.dumps(
            {
                "region": "local-region",
                "project_id": "local-project",
                "service_account": "/tmp/local-sa.json",
                "api_version": "v1alpha",
                "start_time": "2026-01-01T00:00:00Z",
                "end_time": "2026-01-02T00:00:00Z",
                "time_window": 48,
            }
        ),
        encoding="utf-8",
    )

    _run_cli(["config", "set", "--customer-id", "my-customer"])

    saved = json.loads(global_file.read_text(encoding="utf-8"))
    assert saved == {"customer_id": "my-customer"}


def test_config_set_preserves_existing_global_keys_and_updates_multiple_flags(
    isolated_config_dirs,
):
    """Incremental and multi-flag updates keep existing global keys only."""
    global_dir = isolated_config_dirs["global_dir"]
    global_file = isolated_config_dirs["global_file"]
    local_dir = isolated_config_dirs["local_dir"]
    local_file = isolated_config_dirs["local_file"]

    global_dir.mkdir()
    global_file.write_text(
        json.dumps({"customer_id": "existing-customer"}),
        encoding="utf-8",
    )
    local_dir.mkdir()
    local_file.write_text(
        json.dumps(
            {
                "region": "local-region",
                "service_account": "/tmp/local-sa.json",
            }
        ),
        encoding="utf-8",
    )

    _run_cli(["config", "set", "--region", "eu", "--project-id", "my-project"])

    saved = json.loads(global_file.read_text(encoding="utf-8"))
    assert saved == {
        "customer_id": "existing-customer",
        "region": "eu",
        "project_id": "my-project",
    }


def test_config_set_local_does_not_leak_global_defaults(isolated_config_dirs):
    """Setting a local key must not copy unrelated global config values."""
    global_dir = isolated_config_dirs["global_dir"]
    global_file = isolated_config_dirs["global_file"]
    local_file = isolated_config_dirs["local_file"]

    global_dir.mkdir()
    global_file.write_text(
        json.dumps(
            {
                "region": "us",
                "project_id": "global-project",
                "service_account": "/tmp/global-sa.json",
            }
        ),
        encoding="utf-8",
    )

    _run_cli(["config", "set", "--local", "--customer-id", "local-customer"])

    saved_local = json.loads(local_file.read_text(encoding="utf-8"))
    assert saved_local == {"customer_id": "local-customer"}


def test_config_set_explicit_time_window(isolated_config_dirs):
    """Explicitly passed time-range flags are still persisted."""
    global_file = isolated_config_dirs["global_file"]

    _run_cli(["config", "set", "--time-window", "12"])

    saved = json.loads(global_file.read_text(encoding="utf-8"))
    assert saved == {"time_window": 12}


def test_add_time_range_args_suppress_defaults(isolated_config_dirs):
    """add_time_range_args suppresses defaults only when requested."""
    suppressed_parser = argparse.ArgumentParser()
    add_time_range_args(suppressed_parser, suppress_defaults=True)
    suppressed_args = suppressed_parser.parse_args([])
    assert not hasattr(suppressed_args, "start_time")
    assert not hasattr(suppressed_args, "end_time")
    assert not hasattr(suppressed_args, "time_window")

    default_parser = argparse.ArgumentParser()
    add_time_range_args(default_parser, suppress_defaults=False)
    default_args = default_parser.parse_args([])
    assert default_args.time_window == 24
