from pathlib import Path

from scripts import register_personal_config_windows as registration


def test_open_command_runs_launcher_with_clicked_file():
    command = registration.build_open_command(Path(r"C:\Novel Pipeline\启动.bat"))

    assert "启动.bat" in command
    assert "%1" in command
    assert "cmd.exe" in command.lower()
