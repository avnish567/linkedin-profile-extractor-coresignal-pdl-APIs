"""Command-line entry points for PDL and CoreSignal extraction."""

import argparse
import getpass
import json
import os
import subprocess
import sys
import warnings
from collections.abc import Sequence
from pathlib import Path

# Configuration loaders: read TOML files and merge command-line flags
from profile_extractor import credentials
from profile_extractor.config import load_config, read_config_file
from profile_extractor.fetcher import FakeFetcher, Fetcher
from profile_extractor.fetcher.coresignal_fetcher import OUTPUT_DIR, CoreSignalFetcher
from profile_extractor.fetcher.pdl_fetcher import PDLFetcher

# Centralized logging setup
from profile_extractor.logging_setup import setup_logging
from profile_extractor.models import PROVIDER_STOP_REASONS

# Core pipeline execution engine
from profile_extractor.orchestrator import run_pipeline

# ------------------------------------------------------------------------------
# Persistent State Management
# ------------------------------------------------------------------------------
# Local JSON file storing remembered input spreadsheet and output directory paths
# across consecutive CLI runs, eliminating repetitive path typing for users.
STATE_FILE = Path(".run_state.json")


def _load_run_state() -> dict[str, str]:
    """Load previously saved input and output locations from `.run_state.json`.

    Returns:
        Dictionary mapping state keys (e.g., 'last_input', 'last_output') to path strings,
        or an empty dictionary if the state file does not exist or contains invalid JSON.
    """
    # Check if the persistent state file exists on the local disk
    if STATE_FILE.is_file():
        try:
            # Read and parse the JSON state dictionary safely using UTF-8 encoding
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                # Ensure all keys and values are clean strings
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            # If the state file is corrupted or unreadable, safely degrade to an empty state
            return {}
    return {}


def _save_run_state(state: dict[str, str]) -> None:
    """Save last used input and output locations for subsequent runs.

    Args:
        state: Dictionary containing path mappings to persist.
    """
    try:
        # Serialize the state dictionary with 2-space indentation for human inspectability
        STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        # File write failures (e.g. read-only filesystem) must not crash the extraction pipeline
        pass


def _clean_output_path(path_str: str) -> str:
    """Strip redundant prefixes like 'output\\', 'output/', 'output:' if present.

    Handles shorthand patterns where users type 'output\\my_folder' or 'out\\my_folder'
    to indicate that the path is an output destination.

    Args:
        path_str: Raw path string passed by the user.

    Returns:
        Normalized path string with prefix stripped.
    """
    # Strip surrounding whitespace for consistent parsing
    raw = path_str.strip()
    raw_lower = raw.lower()

    # Iterate over common user prefix shorthands to strip
    for prefix in ("output\\", "output/", "output:", "out\\", "out/"):
        if raw_lower.startswith(prefix):
            # Remove the detected prefix and return the stripped remaining path
            return raw[len(prefix) :].strip()

    return raw


def _detect_output_intent(
    input_pos: str | None, output_pos: str | None
) -> tuple[str | None, str | None]:
    """Detect if user passed an output path using flexible CLI shorthand syntax.

    Supports multiple user mental models:
    - `.\\run output "C:\\my_output"` -> recognized as setting output, not input.
    - `.\\run "output\\my_dir"` -> recognized as output directory.
    - `.\\run "C:\\path\\output"` -> recognized as output directory when ending in \\output.
    - `.\\run "profiles.xlsx" "out_dir"` -> standard positional input and output.

    Args:
        input_pos: First positional argument, if provided.
        output_pos: Second positional argument, if provided.

    Returns:
        Tuple of (resolved_input_pos, resolved_output_pos).
    """
    # Case 1: If first argument is literally the keyword 'output' or 'out'
    # Example: .\run output "C:\Users\...\my_folder"
    if input_pos and input_pos.strip().lower() in ("output", "out"):
        # The second argument is the actual output directory; input remains unspecified
        cleaned_out = _clean_output_path(output_pos) if output_pos else None
        return None, cleaned_out

    # Case 2: Clean output_pos if explicitly passed with an 'output\' prefix
    if output_pos:
        output_pos = _clean_output_path(output_pos)

    # Case 3: If only one positional argument was provided, inspect if it indicates an output destination
    if input_pos and not output_pos:
        raw = input_pos.strip()
        raw_lower = raw.lower()

        # Check for directory prefixes: "output\", "output/", "output:", "out\", "out/"
        for prefix in ("output\\", "output/", "output:", "out\\", "out/"):
            if raw_lower.startswith(prefix):
                # The single argument is an output folder; input is resolved from state or config
                return None, raw[len(prefix) :].strip()

        # Check for directory suffixes: "\output" or "/output" (ignoring spreadsheets named output.xlsx)
        if not raw_lower.endswith(".xlsx"):
            cleaned_slash = raw.rstrip("\\/")
            if (
                cleaned_slash.lower().endswith(("\\output", "/output"))
                or cleaned_slash.lower() == "output"
            ):
                return None, raw

    # Default: Return arguments in their standard positional order
    return input_pos, output_pos


def build_parser() -> argparse.ArgumentParser:
    """Construct and configure the argument parser for the profile_extractor CLI.

    Configures subcommands:
    - 'run': Executes profile extraction pipeline (default subcommand).
    - 'login': Checks the selected provider's local key configuration.
    - 'logout': Clears remembered paths.

    Returns:
        Configured ArgumentParser instance.
    """
    parser = argparse.ArgumentParser(
        prog="profile_extractor",
        description="Extract profile data from LinkedIn profile URLs listed in an Excel file.",
    )
    # Define subcommands container
    subparsers = parser.add_subparsers(dest="command", help="Available subcommands")

    # --------------------------------------------------------------------------
    # Subcommand: 'run' (Core extraction pipeline)
    # --------------------------------------------------------------------------
    run_parser = subparsers.add_parser("run", help="Run the profile extraction pipeline")

    run_parser.add_argument("--provider", choices=("pdl", "coresignal"), help="Require the terminal selection to match this provider")

    # Positional shorthand arguments: allows typing `.\run profiles.xlsx output_dir`
    run_parser.add_argument(
        "input_pos",
        nargs="?",
        default=None,
        help="Optional input Excel file (positional shorthand for -i / --input)",
    )
    run_parser.add_argument(
        "output_pos",
        nargs="?",
        default=None,
        help="Optional output directory anywhere on machine (positional shorthand for -o)",
    )

    # Explicit flag arguments
    run_parser.add_argument(
        "--input",
        "-i",
        dest="input_file",
        help="Path to Excel (.xlsx) file containing profile links",
    )
    run_parser.add_argument(
        "--output",
        "-o",
        dest="output_dir",
        help="Directory to save extracted JSON files and reports (can be anywhere on the machine)",
    )
    run_parser.add_argument(
        "--config",
        "-c",
        dest="config_file",
        help="Path to custom config.toml",
    )
    run_parser.add_argument(
        "--max-profiles",
        type=int,
        default=None,
        help="Maximum profiles to process (default: all)",
    )
    run_parser.add_argument(
        "--fake",
        action="store_true",
        help="Run pipeline using FakeFetcher (useful for testing and demo fallback)",
    )
    run_parser.add_argument(
        "--fast",
        action="store_true",
        help="Fast mode: minimal polite delays (0.5s - 1.0s) for quick testing/demos",
    )
    run_parser.add_argument(
        "--prune-stale",
        dest="prune_stale",
        action="store_true",
        default=False,
        help="Prune JSON profiles in output that are not in current input (opt-in)",
    )
    run_parser.add_argument(
        "--disextra",
        dest="disextra",
        action="store_true",
        default=False,
        help=argparse.SUPPRESS,
    )
    run_parser.add_argument(
        "--scrollsteps",
        "--scroolsteps",
        "--scroll-steps",
        dest="scroll_steps",
        type=int,
        default=None,
        help=argparse.SUPPRESS,
    )
    run_parser.add_argument(
        "--steptime",
        "--step-time",
        dest="step_time",
        type=int,
        default=None,
        help=argparse.SUPPRESS,
    )
    run_parser.add_argument(
        "--aboutwait",
        "--about-wait",
        dest="about_wait",
        type=int,
        default=None,
        help=argparse.SUPPRESS,
    )
    run_parser.add_argument(
        "--polite",
        "--delay",
        "--polite-wait",
        dest="polite_delay",
        type=float,
        default=None,
        help="Target polite delay between profiles in seconds (0.0 to 60.0, default: 1.5).",
    )
    run_parser.add_argument(
        "--workers",
        "-w",
        dest="workers",
        type=int,
        default=None,
        help="Number of concurrent workers to partition candidate rows across (1 to 10, default: 1).",
    )
    run_parser.add_argument(
        "--no-open",
        action="store_true",
        default=False,
        help="Do not automatically open output directory in Windows Explorer when run finishes",
    )

    # --------------------------------------------------------------------------
    # Subcommand: 'login' (Local API key check)
    # --------------------------------------------------------------------------
    login_parser = subparsers.add_parser(
        "login",
        help="Check whether the selected provider key is configured locally",
    )
    login_parser.add_argument("--provider", choices=("pdl", "coresignal"), help="Require the terminal selection to match this provider")
    subparsers.add_parser("update-key", help="Save or replace a provider key in Windows Credential Manager")
    subparsers.add_parser("remove-key", help="Remove a provider key from Windows Credential Manager")
    subparsers.add_parser("reset", aliases=["logout"], help="Clear remembered input and output paths")

    # --------------------------------------------------------------------------
    # Subcommand: 'gui' (Graphical user interface)
    # --------------------------------------------------------------------------
    subparsers.add_parser(
        "gui",
        help="Launch the graphical user interface assistant",
    )


    return parser


def _choose_provider(required: str | None) -> str | None:
    if required and os.environ.get("PROFILE_EXTRACTOR_GUI_PROMPT") == "1":
        return required
    choices = {"1": "pdl", "pdl": "pdl", "2": "coresignal", "coresignal": "coresignal"}
    while True:
        try:
            answer = input("Choose an API: [1] PDL, [2] CoreSignal: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("Provider selection cancelled.", file=sys.stderr)
            return None
        selected = choices.get(answer)
        if selected:
            break
        print("Enter 1 or 2.")
    if required and required != selected:
        print(f"Selection differs from --provider {required}. Run cancelled.", file=sys.stderr)
        return None
    return selected


_PROVIDERS = {"pdl": "PDL", "coresignal": "CoreSignal"}


def _prompt_key(provider: str, allow_environment: bool = False) -> str | None:
    name = _PROVIDERS[provider]
    hint = " Or press Enter to use the environment key." if allow_environment else ""
    try:
        with warnings.catch_warnings():
            # Never let getpass fall back to echoing a secret.
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass(f"Paste your {name} API key, then press Enter.{hint} ").strip()
    except (EOFError, KeyboardInterrupt, OSError, getpass.GetPassWarning):
        print("Hidden API key entry cancelled or unavailable.", file=sys.stderr)
        return None
    if not key and allow_environment:
        return ""
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        print(f"Enter a valid {name} key without spaces.", file=sys.stderr)
        return None
    return key


def _run_key(provider: str) -> str | None:
    name = _PROVIDERS[provider]
    variable = f"{provider.upper()}_API_KEY"
    configured = os.environ.get(variable, "").strip()
    if not sys.stdin.isatty() or os.getenv("PROFILE_EXTRACTOR_GUI_PROMPT") == "1":
        if not configured:
            print(f"Set {variable} for a noninteractive run.", file=sys.stderr)
        return configured or None

    can_save = credentials.SUPPORTED
    if can_save:
        try:
            saved = credentials.read(provider)
        except OSError:
            can_save = False
            print("Credential Manager unavailable. Using a key for this run only.", file=sys.stderr)
        else:
            if saved:
                print(f"Using saved {name} API key.")
                return saved

    key = _prompt_key(provider, allow_environment=bool(configured))
    if key == "":
        return configured
    if key and can_save:
        try:
            credentials.save(provider, key)
        except OSError:
            print("Could not save key. Using it for this run only.", file=sys.stderr)
        else:
            print(f"{name} API key saved in Windows Credential Manager.")
    return key


def _manage_key(command: str, provider: str) -> int:
    name = _PROVIDERS[provider]
    variable = f"{provider.upper()}_API_KEY"
    configured = bool(os.environ.get(variable, "").strip())
    try:
        if command == "login":
            if configured or (credentials.SUPPORTED and credentials.read(provider)):
                print(f"{variable} is configured. The next lookup will verify provider access.")
                return 0
            print(f"No key configured. Set {variable} or enter a key during extraction.", file=sys.stderr)
            return 1
        if not credentials.SUPPORTED:
            print(f"Key storage requires Windows. Use {variable} instead.", file=sys.stderr)
            return 1
        if command == "remove-key":
            if credentials.remove(provider):
                print(f"Removed the saved {name} API key.")
            else:
                print(f"No saved {name} API key found.")
            if configured:
                print(f"{variable} is still set in the environment.")
            return 0
        if not sys.stdin.isatty():
            print("Use an interactive terminal to update the key.", file=sys.stderr)
            return 1
        key = _prompt_key(provider)
        if not key:
            return 1
        credentials.save(provider, key)
        print(f"{name} API key saved. The next lookup will verify provider access.")
        return 0
    except OSError:
        print("Could not access Windows Credential Manager. Check your account permissions.", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    """Primary entry point for the profile_extractor CLI execution.

    Coordinates command line argument parsing, subcommand routing, path resolution,
    provider selection, pipeline invocation, and output folder presentation.

    Args:
        argv: Command-line arguments list (defaults to sys.argv[1:]).

    Returns:
        Integer exit code (0 for success, non-zero for error).
    """
    # Default to sys.argv if no explicit arguments sequence was passed
    if argv is None:
        argv = sys.argv[1:]

    # Known subcommand identifiers: if the user typed positional arguments or flags
    # directly (e.g. `.\run profiles.xlsx`), automatically default subcommand to 'run'
    known_commands = [
        "run",
        "login",
        "update-key",
        "remove-key",
        "logout",
        "reset",
        "gui",
        "-h",
        "--help",
    ]
    if not argv or (argv[0] not in known_commands):
        argv = ["run", *argv]

    # Parse command line arguments
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command in ("login", "update-key", "remove-key"):
        provider = _choose_provider(getattr(args, "provider", None))
        return _manage_key(args.command, provider) if provider else 1

    # If no valid subcommand is resolved, display help information
    if not args.command:
        parser.print_help()
        return 0

    if args.command in ("reset", "logout"):
        STATE_FILE.unlink(missing_ok=True)
        print("Remembered input and output paths cleared.")
        return 0

    # ==========================================================================
    # Handler: gui (Graphical User Interface)
    # ==========================================================================
    if args.command == "gui":
        from profile_extractor.gui import launch_gui

        return launch_gui()

    # ==========================================================================
    # Handler: run (Extraction Pipeline Execution)
    # ==========================================================================
    if args.command == "run":
        overrides: dict[str, object] = {}

        # Detect and clean flexible input and output positional intents
        input_pos, output_pos = _detect_output_intent(args.input_pos, args.output_pos)
        input_choice = args.input_file or input_pos
        output_choice = args.output_dir or output_pos

        # Load persisted path state and base config file
        run_state = _load_run_state()
        config_data = read_config_file(args.config_file)

        # ----------------------------------------------------------------------
        # 1. Resolve Input Spreadsheet Path
        # Precedence: Explicit CLI arg > Remembered run state > config.toml
        # ----------------------------------------------------------------------
        if not args.fake and not input_choice:
            default = run_state.get("last_input") or config_data.get("input_file")
            hint = f" [{default}]" if default else ""
            try:
                entered = input(f"Excel file containing LinkedIn URLs{hint}: ").strip().strip('"')
            except (EOFError, KeyboardInterrupt):
                return 1
            input_choice = entered or default

        input_path: Path | None = None
        if input_choice:
            candidate = Path(input_choice)
            # If candidate is a directory, automatically select the newest spreadsheet file
            if candidate.is_dir():
                cand_files = sorted(
                    [
                        p
                        for p in candidate.glob("*")
                        if p.suffix.lower() in (".xlsx", ".xlsm", ".csv")
                        and not p.name.startswith("~$")
                    ],
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if cand_files:
                    input_path = cand_files[0]
                else:
                    print(
                        f"\n[ERROR] No candidate files (.xlsx, .csv) found in: {candidate}\n",
                        file=sys.stderr,
                    )
                    return 1
            elif candidate.is_file():
                # Direct file path exists
                input_path = candidate
            else:
                # Desktop fallback: check if user provided only a filename that exists on Desktop
                desktop_fallback = Path.home() / "Desktop" / candidate.name
                if desktop_fallback.is_file():
                    input_path = desktop_fallback
                else:
                    print(
                        f"\n[ERROR] Specified input file does not exist: {candidate}\n",
                        file=sys.stderr,
                    )
                    return 1
            # Persist the newly specified input path
            run_state["last_input"] = str(input_path.resolve())
        elif run_state.get("last_input"):
            # Check previously remembered input path
            remembered = Path(run_state["last_input"])
            if remembered.is_file():
                input_path = remembered
            else:
                # Remove stale entry if file was deleted or moved
                run_state.pop("last_input", None)
                _save_run_state(run_state)
        elif config_data.get("input_file"):
            # Fall back to path configured in config.toml
            cfg_in = Path(str(config_data["input_file"]))
            if cfg_in.is_file():
                input_path = cfg_in
            else:
                print(
                    f"\n[ERROR] input_file configured in config.toml does not exist: {cfg_in}\n",
                    file=sys.stderr,
                )
                return 1

        # Fail honestly if no input file was provided, remembered, or configured
        if not input_path:
            print("\n" + "=" * 70, file=sys.stderr)
            print("[ERROR] No input spreadsheet provided.", file=sys.stderr)
            print(
                "You must specify an Excel (.xlsx/.xlsm) or CSV file with candidate URLs.",
                file=sys.stderr,
            )
            print("\nUsage example:", file=sys.stderr)
            print(r'  .\run "C:\path\to\profiles.xlsx"', file=sys.stderr)
            print(r'  .\run "C:\path\to\profiles.xlsx" "C:\path\to\output_dir"', file=sys.stderr)
            print("=" * 70 + "\n", file=sys.stderr)
            return 1

        api_key = None
        if not args.fake:
            args.provider = _choose_provider(args.provider)
            if not args.provider:
                return 1
            api_key = _run_key(args.provider)
            if not api_key:
                return 1

        overrides["input_file"] = input_path

        # ----------------------------------------------------------------------
        # 2. Resolve Output Directory Path
        # Precedence: Explicit CLI arg > Remembered run state > config.toml > 'output'
        # ----------------------------------------------------------------------
        out_dir_path: Path
        if args.provider == "coresignal":
            out_dir_path = Path(OUTPUT_DIR)
            if output_choice and Path(output_choice).resolve() != out_dir_path.resolve():
                print(f"CoreSignal output goes in {out_dir_path}. Omit the output argument.", file=sys.stderr)
                return 1
            if run_state.get("last_output") and Path(run_state["last_output"]).resolve() == out_dir_path.resolve():
                print("CoreSignal destination is also the remembered PDL folder. Select a different PDL folder first.", file=sys.stderr)
                return 1
        elif output_choice:
            candidate_out = Path(output_choice)
            # Guard against specifying an existing file path as the output directory
            if candidate_out.is_file():
                print(
                    f"\n[ERROR] Output directory is a file, not a directory: {candidate_out}\n",
                    file=sys.stderr,
                )
                return 1
            out_dir_path = candidate_out
            run_state["last_output"] = str(out_dir_path.resolve())
        elif run_state.get("last_output"):
            # Check previously remembered output path
            rem_out = Path(run_state["last_output"])
            if rem_out.is_file():
                run_state.pop("last_output", None)
                out_dir_path = Path("output")
            else:
                out_dir_path = rem_out
        elif config_data.get("output_dir"):
            # Fall back to path configured in config.toml
            out_dir_path = Path(str(config_data["output_dir"]))
        else:
            # Default to standard project output/ directory
            out_dir_path = Path("output")

        # Validate that output directory can be created or written to
        try:
            out_dir_path.mkdir(parents=True, exist_ok=True)
            overrides["output_dir"] = out_dir_path
        except Exception as out_err:
            print(
                f"\n[ERROR] Cannot write to output directory '{out_dir_path}': {out_err}\n",
                file=sys.stderr,
            )
            if args.provider == "pdl":
                run_state.pop("last_output", None)
            _save_run_state(run_state)
            return 1

        # Persist resolved paths for future runs
        _save_run_state(run_state)

        # ----------------------------------------------------------------------
        # 3. Apply Optional Operational Flags
        # ----------------------------------------------------------------------
        if args.max_profiles is not None:
            overrides["max_profiles"] = args.max_profiles
        if args.fast:
            overrides["delay_seconds_min"] = 0.5
            overrides["delay_seconds_max"] = 1.0
        if getattr(args, "prune_stale", False):
            overrides["prune_stale"] = True
        if getattr(args, "disextra", False):
            overrides["disextra"] = True
        if getattr(args, "scroll_steps", None) is not None:
            if not (0 <= args.scroll_steps <= 100):
                print(
                    f"Error: --scrollsteps must be between 0 and 100 (got {args.scroll_steps})",
                    file=sys.stderr,
                )
                return 1
            overrides["scroll_steps"] = args.scroll_steps
        if getattr(args, "step_time", None) is not None:
            if not (50 <= args.step_time <= 5000):
                print(
                    f"Error: --steptime must be between 50 and 5000 ms (got {args.step_time})",
                    file=sys.stderr,
                )
                return 1
            overrides["scroll_step_delay_ms"] = args.step_time
        if getattr(args, "about_wait", None) is not None:
            if not (0 <= args.about_wait <= 30000):
                print(
                    f"Error: --aboutwait must be between 0 and 30000 ms (got {args.about_wait})",
                    file=sys.stderr,
                )
                return 1
            overrides["about_wait_ms"] = args.about_wait
        if getattr(args, "polite_delay", None) is not None:
            if not (0.0 <= args.polite_delay <= 60.0):
                print(
                    f"Error: --polite must be between 0.0 and 60.0s (got {args.polite_delay})",
                    file=sys.stderr,
                )
                return 1
            overrides["polite_delay"] = args.polite_delay
        if getattr(args, "workers", None) is not None:
            if not (1 <= args.workers <= 10):
                print(
                    f"Error: --workers must be between 1 and 10 (got {args.workers})",
                    file=sys.stderr,
                )
                return 1
            overrides["workers"] = args.workers

        # Load complete runtime configuration with all overrides merged
        config = load_config(args.config_file, overrides=overrides)
        setup_logging(level=config.log_level)
        print(f"Reading candidate spreadsheet: {config.input_file}")
        print(f"Output directory: {config.output_dir}")
        if config.workers > 1:
            print(f"Workers: {config.workers} concurrent workers")

        # ----------------------------------------------------------------------
        # 4. Instantiate Fetcher for the selected provider
        # ----------------------------------------------------------------------
        fetcher: Fetcher
        if args.fake:
            fetcher = FakeFetcher()
        else:
            try:
                if args.provider == "pdl":
                    fetcher = PDLFetcher(timeout_seconds=config.page_timeout_seconds, api_key=api_key)
                    provider_name = "People Data Labs Person Enrichment"
                else:
                    fetcher = CoreSignalFetcher(
                        timeout_seconds=config.page_timeout_seconds, api_key=api_key
                    )
                    provider_name = "CoreSignal"
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            print(f"Provider: {provider_name}")

        # ----------------------------------------------------------------------
        # 5. Execute Pipeline and Pop Output Folder in Windows Explorer
        # ----------------------------------------------------------------------
        try:
            # Run the extraction workflow across all rows
            summary = run_pipeline(config, fetcher)
            print(
                f"Execution finished: {summary.ok_count} OK, "
                f"{summary.unreachable_count} Unreachable, "
                f"{summary.not_processed_count} Not Processed. "
                f"Output saved to {summary.output_dir}"
            )
            # Automatically pop open a single Windows File Explorer window directly into profiles/
            # (Skipped if --no-open was requested, preventing Windows from locking the output folder)
            if not getattr(args, "no_open", False):
                try:
                    profiles_dir = config.output_dir / "profiles"
                    abs_output = (
                        profiles_dir.resolve() if profiles_dir.is_dir() else config.output_dir.resolve()
                    )
                    abs_output.mkdir(parents=True, exist_ok=True)
                    print(f"Opening output folder: {abs_output}")
                    if sys.platform == "win32":
                        opened = False
                        # Primary mechanism: os.startfile() invokes native Windows shell association
                        try:
                            os.startfile(str(abs_output))
                            opened = True
                        except Exception:
                            pass
                        # Secondary fallback: launch explorer.exe directly via subprocess
                        if not opened:
                            try:
                                subprocess.Popen(f'explorer "{abs_output}"', shell=True)
                            except Exception:
                                pass
                except Exception:
                    # Explorer popup errors must never prevent returning success code
                    pass

            if any(reason.value in summary.unreachable_by_reason for reason in PROVIDER_STOP_REASONS):
                print(f"{args.provider.upper()} stopped the run. See unreachable_profiles.xlsx for details.", file=sys.stderr)
                return 1
            if summary.rows_valid > 0 and summary.ok_count == 0:
                print(
                    "\n[WARNING] Pipeline completed with 0 successful profiles extracted. "
                    "See unreachable_profiles.xlsx for the reason for each lookup.",
                    file=sys.stderr,
                )
                return 2

            return 0
        except Exception as e:
            print(f"Error executing pipeline: {e}", file=sys.stderr)
            return 1

    return 0


if __name__ == "__main__":
    # Script entry point when executed directly
    sys.exit(main())
