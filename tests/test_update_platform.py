import base64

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
    assert calls and calls[0][:3] == ["powershell", "-NoProfile", "-EncodedCommand"]
    script = base64.b64decode(calls[0][3]).decode("utf-16le")
    assert str(app_root / "启动.bat") in script
    assert "$ErrorActionPreference = 'Stop'" in script


def test_windows_shortcut_is_created_for_a_unicode_launcher_path(tmp_path):
    app_root = tmp_path / "安装目录"
    app_root.mkdir()
    (app_root / "启动.bat").write_text("@echo off\n", encoding="utf-8")

    shortcut = update_platform.ensure_windows_desktop_shortcut(app_root, tmp_path / "Desktop")

    assert shortcut.is_file()


def test_macos_entrypoint_must_be_executable(tmp_path, monkeypatch):
    command = tmp_path / "Open_GUI.command"
    command.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(update_platform, "is_executable", lambda _: False)

    try:
        update_platform.verify_platform_entrypoint(tmp_path, "macos")
    except RuntimeError as exc:
        assert "executable" in str(exc)
    else:
        raise AssertionError("A non-executable macOS launcher must be rejected")

    monkeypatch.setattr(update_platform, "is_executable", lambda _: True)
    update_platform.verify_platform_entrypoint(tmp_path, "macos")
