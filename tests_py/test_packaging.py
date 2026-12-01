"""Tests for desktop packaging script configuration."""

from pathlib import Path


def test_build_desktop_script_avoids_webview_plugin_conflict_and_checks_exit_code() -> None:
    script = Path("app/packaging/build_desktop.ps1").read_text(encoding="utf-8")
    assert "--include-package=webview" not in script
    assert "$LASTEXITCODE" in script
