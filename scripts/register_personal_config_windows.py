"""Register the private configuration-package extension for the current user."""
from __future__ import annotations

import sys
from pathlib import Path


EXTENSION = ".novelvideoconfig"
PROG_ID = "NovelVideoPipeline.PersonalConfig"


def build_open_command(launcher: Path) -> str:
    return f'cmd.exe /d /c ""{Path(launcher)}" "%1""'


def register_file_association(launcher: Path) -> None:
    if sys.platform != "win32":
        return
    import winreg

    classes = r"Software\Classes"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, classes + "\\" + EXTENSION) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, PROG_ID)
    command_path = classes + "\\" + PROG_ID + r"\shell\open\command"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, command_path) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, build_open_command(launcher))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: register_personal_config_windows.py <启动.bat>")
    register_file_association(Path(sys.argv[1]).resolve())
