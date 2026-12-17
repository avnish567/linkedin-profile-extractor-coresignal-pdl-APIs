"""Unit and integration tests for profile_extractor.gui."""

import tkinter as tk
from collections.abc import Iterator
from pathlib import Path
from tkinter import messagebox

import pytest

from profile_extractor.cli import build_parser
from profile_extractor.gui import ExtractorApp, _load_run_state, _save_run_state


@pytest.fixture(scope="module")
def tk_interpreter() -> Iterator[tk.Tk]:
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def root(tk_interpreter: tk.Tk) -> Iterator[tk.Tk]:
    yield tk_interpreter
    for callback in tk_interpreter.after_info():
        tk_interpreter.after_cancel(callback)
    for widget in tk_interpreter.winfo_children():
        widget.destroy()


def test_cli_gui_subcommand_registration() -> None:
    """Verify that 'gui' is registered as a recognized CLI subcommand."""
    parser = build_parser()
    args = parser.parse_args(["gui"])
    assert args.command == "gui"


def test_gui_run_state_io(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify loading and saving path history in the GUI module."""
    mock_state_file = tmp_path / ".run_state.json"
    monkeypatch.setattr("profile_extractor.gui.STATE_FILE", mock_state_file)

    # Empty initially
    assert _load_run_state() == {}

    # Save and reload
    _save_run_state({"last_input": "candidates.xlsx", "last_output": "out_dir"})
    loaded = _load_run_state()
    assert loaded["last_input"] == "candidates.xlsx"
    assert loaded["last_output"] == "out_dir"


def test_gui_app_initialization_and_slider_events(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ExtractorApp initializes with expected defaults and handles slider callbacks."""
    mock_state_file = tmp_path / ".run_state.json"
    monkeypatch.setattr("profile_extractor.gui.STATE_FILE", mock_state_file)

    app = ExtractorApp(root)

    # Check default reactive variable values
    assert app.workers_var.get() == 1
    assert app.prune_var.get() is False
    assert app.polite_delay_var.get() == 1.5
    assert app.status_var.get() == "Ready"

    # Test slider change callbacks
    app._on_polite_slider_change("3.5")
    assert "3.5 s" in app.polite_delay_lbl.cget("text")

    # Test logging helper
    app._log_line("[INFO] Testing log output\n")
    log_content = app.log_text.get("1.0", tk.END)
    assert "Testing log output" in log_content

    # Test log clear
    app._clear_log()
    assert app.log_text.get("1.0", tk.END).strip() == ""

    # Test toggle UI state helper
    app._set_running_state(True)
    assert str(app.start_btn.cget("state")) == str(tk.DISABLED)
    assert str(app.purge_btn.cget("state")) == str(tk.DISABLED)
    assert str(app.stop_btn.cget("state")) == str(tk.NORMAL)

    app._set_running_state(False)
    assert str(app.start_btn.cget("state")) == str(tk.NORMAL)
    assert str(app.purge_btn.cget("state")) == str(tk.NORMAL)
    assert str(app.stop_btn.cget("state")) == str(tk.DISABLED)



def test_gui_purge_presets(root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify that _purge_presets deletes path settings and clears entry variables."""
    mock_state_file = tmp_path / ".run_state.json"
    mock_auth_file = tmp_path / "mock_auth_state.json"
    mock_state_file.write_text('{"last_input": "abc", "last_output": "xyz"}', encoding="utf-8")
    mock_auth_file.write_text('{"cookies": []}', encoding="utf-8")

    monkeypatch.setattr("profile_extractor.gui.STATE_FILE", mock_state_file)

    def _mock_confirm(*_args: object, **_kwargs: object) -> bool:
        return True

    monkeypatch.setattr(messagebox, "askyesno", _mock_confirm)

    app = ExtractorApp(root)
    app.input_var.set("some_path.xlsx")
    app.output_var.set("custom_output")

    app._purge_presets()

    assert not mock_state_file.exists()
    assert mock_auth_file.exists()
    assert app.input_var.get() == ""
    assert app.output_var.get() == "output_via_PDL_API"
    assert app.status_var.get() == "Presets Purged"



@pytest.mark.parametrize("provider", ["PDL", "CoreSignal"])
def test_gui_workers_in_command(provider: str, root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify that specifying workers in GUI appends --workers to the CLI command."""
    mock_state_file = tmp_path / ".run_state.json"
    monkeypatch.setattr("profile_extractor.gui.STATE_FILE", mock_state_file)

    mock_input = tmp_path / "test.xlsx"
    mock_input.write_text("dummy", encoding="utf-8")

    spawned_cmd: list[str] = []

    class DummyProc:
        stdout: object = None

        def poll(self) -> int:
            return 0

    def mock_popen(cmd: object, **_kwargs: object) -> DummyProc:
        nonlocal spawned_cmd
        if isinstance(cmd, (list, tuple)):
            spawned_cmd = [str(x) for x in cmd]
        return DummyProc()

    monkeypatch.setattr("subprocess.Popen", mock_popen)

    app = ExtractorApp(root)
    app.input_var.set(str(mock_input))
    app.output_var.set(str(tmp_path / "out"))
    assert app.provider_var.get() == "PDL"
    app.provider_var.set("CoreSignal")
    assert app.output_var.get() == "Output_Via_CoreSignal_API"
    app.provider_var.set("PDL")
    assert app.output_var.get() == "output_via_PDL_API"
    assert app.output_entry.instate(["readonly"])
    app.provider_var.set(provider)
    app.workers_var.set(4)

    app._start_extraction()

    assert spawned_cmd[spawned_cmd.index("--provider") + 1] == provider.lower()
    assert spawned_cmd[spawned_cmd.index("--output") + 1] == app.output_var.get()
    assert "--workers" in spawned_cmd
    w_idx = spawned_cmd.index("--workers")
    assert spawned_cmd[w_idx + 1] == "4"



def test_gui_console_expand_toggle(
    root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify console expand/restore button."""
    mock_state_file = tmp_path / ".run_state.json"
    monkeypatch.setattr("profile_extractor.gui.STATE_FILE", mock_state_file)

    app = ExtractorApp(root)

    # Initially not expanded: both panes are present in PanedWindow
    assert str(app._console_expanded) == "False"
    assert len(app.paned_window.panes()) == 2  # type: ignore[no-untyped-call]
    assert "Expand" in str(app.toggle_console_btn.cget("text"))

    # Expand console: top controls hidden, bottom pane takes full window
    app._toggle_console_expand()
    assert str(app._console_expanded) == "True"
    assert len(app.paned_window.panes()) == 1  # type: ignore[no-untyped-call]
    assert "Restore" in str(app.toggle_console_btn.cget("text"))

    # Restore console: top controls re-inserted at index 0
    app._toggle_console_expand()
    assert str(app._console_expanded) == "False"
    assert len(app.paned_window.panes()) == 2  # type: ignore[no-untyped-call]
    assert "Expand" in str(app.toggle_console_btn.cget("text"))


def test_gui_zero_ok_detection_avoids_multiples_of_ten(
    root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify '30 OK' does not falsely trigger the '0 OK' zero-profiles warning."""
    import io

    mock_state_file = tmp_path / ".run_state.json"
    monkeypatch.setattr("profile_extractor.gui.STATE_FILE", mock_state_file)

    app = ExtractorApp(root)

    class MockProc:
        def __init__(self, output: str) -> None:
            self.stdout = io.StringIO(output)

        def wait(self) -> int:
            return 0

    # 30 OK must NOT set _last_run_had_zero_ok
    app._last_run_had_zero_ok = False
    app.process = MockProc("Execution finished: 30 OK, 0 Unreachable\n")  # type: ignore[assignment]
    app._stream_output()
    assert app._last_run_had_zero_ok is False

    # Genuine 0 OK MUST set _last_run_had_zero_ok
    app._last_run_had_zero_ok = False
    app.process = MockProc("Execution finished: 0 OK, 30 Unreachable\n")  # type: ignore[assignment]
    app._stream_output()
    assert app._last_run_had_zero_ok is True


def test_gui_entry_points(monkeypatch):
    from profile_extractor import cli, gui

    monkeypatch.setattr(gui, "launch_gui", lambda: 17)
    assert gui.main() == 17
    assert cli.main(["gui"]) == 17


@pytest.mark.parametrize("provider", ["pdl", "coresignal"])
def test_gui_provider_needs_no_input(monkeypatch, provider):
    from profile_extractor.cli import _choose_provider

    monkeypatch.setenv("PROFILE_EXTRACTOR_GUI_PROMPT", "1")
    assert _choose_provider(provider) == provider
