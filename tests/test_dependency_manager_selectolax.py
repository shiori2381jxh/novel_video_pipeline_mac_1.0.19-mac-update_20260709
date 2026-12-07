from __future__ import annotations

from types import SimpleNamespace

from app import dependency_manager


def _selectolax_requirement():
    return next(req for req in dependency_manager.PYTHON_REQUIREMENTS if req.dist == "selectolax")


def test_selectolax_lexbor_import_failure_is_reported_as_broken(monkeypatch):
    requirement = _selectolax_requirement()
    imported = []
    monkeypatch.setattr(dependency_manager.importlib.metadata, "version", lambda _dist: "1.0.2")

    def import_module(name):
        imported.append(name)
        if name == "selectolax.lexbor":
            raise ImportError("DLL load failed while importing lexbor")
        return object()

    monkeypatch.setattr(dependency_manager.importlib, "import_module", import_module)
    status = dependency_manager._check_python_requirement(requirement)

    assert not status.ok
    assert status.installed == "1.0.2"
    assert "selectolax.lexbor" in imported
    assert "DLL load failed" in status.detail


def test_broken_selectolax_triggers_forced_reinstall(monkeypatch):
    broken = dependency_manager.DependencyStatus(name="selectolax", ok=False, installed="1.0.2")
    calls = []
    monkeypatch.setattr(dependency_manager, "check_python_requirements", lambda **_kwargs: [broken])
    monkeypatch.setattr(dependency_manager, "force_reinstall_selectolax", lambda _log: calls.append("force"))
    monkeypatch.setattr(dependency_manager, "install_python_requirements", lambda *_args: calls.append("install"))
    monkeypatch.setattr(dependency_manager, "check_tkinter_runtime", lambda: dependency_manager.DependencyStatus("tk", True))
    monkeypatch.setattr(dependency_manager, "_save_report", lambda _report: None)
    monkeypatch.setattr(dependency_manager.config, "get", lambda key, default=None: True if key == "dependency_auto_install_python" else default)

    dependency_manager.ensure_dependencies(scope="core")
    assert calls == ["force", "install"]


def test_force_reinstall_uses_selectolax_version_range(monkeypatch):
    commands = []
    monkeypatch.setattr(dependency_manager, "_ensure_pip", lambda _log: True)
    monkeypatch.setattr(dependency_manager.config, "get", lambda _key, default=None: default)
    monkeypatch.setattr(
        dependency_manager, "_run",
        lambda command, **_kwargs: commands.append(command) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )

    dependency_manager.force_reinstall_selectolax(lambda _message: None)
    assert commands == [[
        dependency_manager.sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
        "--upgrade", "--force-reinstall", "selectolax>=1.0,<2",
    ]]
