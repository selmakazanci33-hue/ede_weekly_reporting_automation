"""Command-line entry point: ``python -m ede <command>``."""

from __future__ import annotations

import argparse
import logging
import sys
import uuid
from pathlib import Path

from ede.config import ConfigurationError, MissingVerifiedInformation, load_settings
from ede.logging_setup import configure_logging

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2
EXIT_PENDING = 3
EXIT_CANCELLED = 130

PENDING_COMMANDS = {
    "extract": "Live extraction of the Breakdown widget",
    "reconcile-csv": "Manual CSV reconciliation",
    "snapshot": "Weekly as-of snapshot",
    "reports": "Report regeneration",
}
PENDING_REASON = (
    "PENDING: requires the live discovery results to be reviewed first. Run `python -m ede discover` on the "
    "corporate laptop, review reports/discovery/ede_widget_discovery.html, then the parser (Phase 3) and "
    "later phases are implemented against the observed definition."
)

logger = logging.getLogger("ede")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ede",
                                     description="Georgia Access EDE partner-issuer weekly reporting automation")
    parser.add_argument("--env-file", help="Path to the .env file (default: project .env)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-connection", help="Authenticate and confirm the dashboard's own JAQL traffic")
    discover = sub.add_parser("discover", help="Observe the EDE dashboard and report the target widgets")
    discover.add_argument("--interactive", action="store_true",
                          help="Pause after automatic scrolling so the operator can scroll manually")
    discover.add_argument("--max-scroll-steps", type=int, default=None)
    discover.add_argument("--save-aggregate-response", action="store_true",
                          help="Also save the aggregate Breakdown response under runtime/private (internal data)")
    run = sub.add_parser("run", help="Log in, extract each configured plan year, and write the weekly reports")
    run.add_argument("--reconcile-csv", action="append", default=[], metavar="YEAR=PATH",
                     help="Optional manual CSV control for one plan year (not a data source)")
    for name, help_text in PENDING_COMMANDS.items():
        sub.add_parser(name, help=f"{help_text} (pending live discovery review)")
    return parser


def _safe_console() -> None:
    """Windows consoles and redirected output may not be UTF-8; never fail on a widget title."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> int:
    _safe_console()
    args = build_parser().parse_args(argv)
    if args.command in PENDING_COMMANDS:
        configure_logging()
        print(f"{PENDING_COMMANDS[args.command]}: {PENDING_REASON}")
        return EXIT_PENDING

    try:
        settings = load_settings(Path(args.env_file) if args.env_file else None)
    except MissingVerifiedInformation as exc:
        configure_logging()
        print(f"STOP: {exc}")
        return EXIT_CONFIG
    except ConfigurationError as exc:
        configure_logging()
        print(f"Configuration error: {exc}")
        return EXIT_CONFIG

    configure_logging(settings.log_format, settings.logs_dir)
    run_id = uuid.uuid4().hex[:12]
    logger.info("Run %s: %s", run_id, args.command)
    try:
        if args.command == "check-connection":
            from ede.discovery.check_connection import run_check_connection

            return EXIT_OK if run_check_connection(settings) else EXIT_FAILED
        if args.command == "discover":
            from ede.discovery.evaluate import BLOCKED
            from ede.discovery.runner import run_discovery

            if args.max_scroll_steps is not None and args.max_scroll_steps < 0:
                print("--max-scroll-steps must not be negative")
                return EXIT_CONFIG
            outcome = run_discovery(settings, interactive=args.interactive,
                                    max_scroll_steps=args.max_scroll_steps,
                                    save_response=args.save_aggregate_response)
            return EXIT_FAILED if outcome.result.status == BLOCKED else EXIT_OK
        if args.command == "run":
            from ede.reporting.pipeline import run_weekly

            return run_weekly(settings, reconcile_csvs=args.reconcile_csv)
    except MissingVerifiedInformation as exc:
        print(f"STOP: {exc}")
        return EXIT_CONFIG
    except KeyboardInterrupt:
        print("\nCancelled by the operator (Ctrl+C).")
        logger.warning("Run %s cancelled by the operator", run_id)
        return EXIT_CANCELLED
    except Exception as exc:
        logger.error("Run %s failed: %s: %s", run_id, type(exc).__name__, str(exc).splitlines()[0] if str(exc) else "")
        return EXIT_FAILED
    return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
