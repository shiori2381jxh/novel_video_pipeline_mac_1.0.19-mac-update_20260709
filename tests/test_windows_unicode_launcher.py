from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_windows_entrypoint_delegates_to_unicode_safe_powershell_launcher():
    entrypoint = (ROOT / "启动.bat").read_text(encoding="utf-8")
    launcher = ROOT / "scripts" / "start_gui_windows.ps1"

    assert "start_gui_windows.ps1" in entrypoint
    assert "powershell.exe" in entrypoint.lower()
    assert launcher.exists()
    assert "$PSScriptRoot" in launcher.read_text(encoding="utf-8")
