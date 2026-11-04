from app import update_platform


def test_windows_shortcut_uses_installed_launcher(tmp_path):
    app_root = tmp_path / "installed"
    app_root.mkdir()
    (app_root / "启动.bat").write_text("@echo off\n", encoding="utf-8")
    calls = []

    shortcut = update_platform.ensure_windows_desktop_shortcut(
        app_root, tmp_path / "Desktop", runner=calls.append
    )

    assert shortcut == tmp_path / "Desktop" / "Novel Video Pipeline.lnk"
    assert calls and str(app_root / "启动.bat") in calls[0]
    assert "$ErrorActionPreference = 'Stop'" in calls[0]
