# Copyright 2025 Google LLC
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
"""Google SecOps CLI config commands"""

from secops.cli.constants import CONFIG_FILE
from secops.cli.utils.common_args import (
    add_chronicle_args,
    add_common_args,
    add_time_range_args,
)
from secops.cli.utils.config_utils import load_config, save_config


def setup_config_command(subparsers):
    """Set up the config command parser.

    Args:
        subparsers: Subparsers object to add to
    """
    config_parser = subparsers.add_parser(
        "config", help="Manage CLI configuration"
    )
    config_subparsers = config_parser.add_subparsers(help="Config command")
    config_parser.set_defaults(func=lambda args: config_parser.print_help())

    # Set config command
    set_parser = config_subparsers.add_parser(
        "set", help="Set configuration values"
    )
    set_parser.add_argument(
        "--local",
        action="store_true",
        help="Save configuration to current directory (.secops/config.json)",
    )
    add_chronicle_args(set_parser, suppress_defaults=True)
    add_common_args(set_parser, suppress_defaults=True)
    add_time_range_args(set_parser, suppress_defaults=True)
    set_parser.set_defaults(
        func=handle_config_set_command,
        customer_id=None,
        project_id=None,
        region=None,
        api_version=None,
        service_account=None,
        start_time=None,
        end_time=None,
        time_window=None,
    )

    # View config command
    view_parser = config_subparsers.add_parser(
        "view", help="View current configuration"
    )
    view_parser.add_argument(
        "--local",
        action="store_true",
        help="View configuration of current directory (.secops/config.json)",
    )
    view_parser.set_defaults(func=handle_config_view_command)

    # Clear config command
    clear_parser = config_subparsers.add_parser(
        "clear", help="Clear current configuration"
    )
    clear_parser.set_defaults(func=handle_config_clear_command)


def handle_config_set_command(args, chronicle=None):
    """Handle config set command.

    Args:
        args: Command line arguments
        chronicle: Not used for this command
    """
    scope = "local" if args.local else "global"
    config = load_config(scope=scope)

    # Update config with new values
    if getattr(args, "customer_id", None):
        config["customer_id"] = args.customer_id
    if getattr(args, "project_id", None):
        config["project_id"] = args.project_id
    if getattr(args, "region", None):
        config["region"] = args.region
    if getattr(args, "api_version", None):
        config["api_version"] = args.api_version
    if getattr(args, "service_account", None):
        config["service_account"] = args.service_account
    if getattr(args, "start_time", None):
        config["start_time"] = args.start_time
    if getattr(args, "end_time", None):
        config["end_time"] = args.end_time
    if getattr(args, "time_window", None) is not None:
        config["time_window"] = args.time_window

    save_config(config, local=args.local)
    target = "local" if args.local else "global"
    print(f"Configuration saved to {target} config file")

    # Unused argument
    _ = (chronicle,)


def handle_config_view_command(args, chronicle=None):
    """Handle config view command.

    Args:
        args: Command line arguments
        chronicle: Not used for this command
    """
    scope = "local" if args.local else "global"
    config = load_config(scope=scope)

    if not config:
        print("No configuration found.")
        return

    print(f"Current {scope} configuration:")
    for key, value in config.items():
        print(f"  {key}: {value}")

    # Unused arguments
    _ = (args, chronicle)


def handle_config_clear_command(args, chronicle=None):
    """Handle config clear command.

    Args:
        args: Command line arguments
        chronicle: Not used for this command
    """
    if CONFIG_FILE.exists():
        CONFIG_FILE.unlink()
        print("Configuration cleared.")
    else:
        print("No configuration found.")

    # Unused arguments
    _ = (args, chronicle)
