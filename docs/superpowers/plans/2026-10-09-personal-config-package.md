# 个人配置包 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 通过 GUI 右键或 Windows 双击配置包，安全迁移 API Key、所有方案、浏览器登录资料和词库。

**Architecture:** 新建独立 ZIP 包模块处理导出、验证、备份和恢复；GUI 仅做菜单、确认与启动参数交接；启动脚本仅注册 HKCU 文件关联并转发参数。

**Tech Stack:** Python 3.12、zipfile/json/shutil/tempfile、Tkinter、pytest、winreg。

## Global Constraints

- `.novelvideoconfig` 含 API Key 和浏览器登录状态，确认框必须明确警告。
- 仅打包 `settings.json`、`profiles/`、`chrome_debug_profiles/`、`pronunciation_dictionaries/`。
- 拒绝未知 ZIP 条目、绝对路径、`..` 路径和无效 JSON；失败时不得修改目标数据。
- 导入前备份到 `data/backups/personal_config_import_<timestamp>/`，保留备份。
- 关联只写入 `HKCU\\Software\\Classes`，不要求管理员权限。

---

### Task 1: 配置包 API

**Files:**

- Create: `app/personal_config_package.py`
- Create: `tests/test_personal_config_package.py`

**Interfaces:**

- Produces: `PERSONAL_CONFIG_EXTENSION = ".novelvideoconfig"`.
- Produces: `export_personal_config_package(destination: Path, *, data_dir: Path = DATA_DIR) -> Path`.
- Produces: `inspect_personal_config_package(package_path: Path) -> dict[str, object]`.

- [ ] **Step 1: Write a failing export/inspection test**

```python
def test_export_contains_only_personal_data(tmp_path):
    data = _make_data(tmp_path / "data", key="sk-private", profile="我的方案", cookie=b"login")
    (data / "jobs").mkdir()
    (data / "jobs" / "excluded.txt").write_text("no", encoding="utf-8")
    package = export_personal_config_package(tmp_path / "mine.novelvideoconfig", data_dir=data)
    assert inspect_personal_config_package(package)["profile_count"] == 1
    with zipfile.ZipFile(package) as archive:
        assert "settings.json" in archive.namelist()
        assert "profiles/我的方案.json" in archive.namelist()
        assert "chrome_debug_profiles/Account 1/Cookies" in archive.namelist()
        assert "pronunciation_dictionaries/我的方案.txt" in archive.namelist()
        assert not any(name.startswith("jobs/") for name in archive.namelist())
```

- [ ] **Step 2: Verify it fails**

Run: `python -m pytest tests/test_personal_config_package.py::test_export_contains_only_personal_data -v`

Expected: FAIL because `app.personal_config_package` does not exist.

- [ ] **Step 3: Implement the smallest archive API**

```python
PERSONAL_CONFIG_EXTENSION = ".novelvideoconfig"
MANIFEST_NAME = "personal_config_manifest.json"

def export_personal_config_package(destination: Path, *, data_dir: Path = DATA_DIR) -> Path: ...
def inspect_personal_config_package(package_path: Path) -> dict[str, object]: ...
```

Write a versioned manifest. Permit only the manifest, `settings.json`, `profiles/*.json`, and files below the two allowed optional directories. Use `PurePosixPath`; reject absolute paths and any `".."` segment. Parse manifest, settings and profile JSON objects before returning metadata.

- [ ] **Step 4: Verify it passes**

Run: `python -m pytest tests/test_personal_config_package.py::test_export_contains_only_personal_data -v`

Expected: PASS.

- [ ] **Step 5: Test and implement rejection behavior**

```python
@pytest.mark.parametrize("name", ["../settings.json", "/settings.json", "jobs/secret.txt"])
def test_inspect_rejects_unsafe_or_unknown_members(tmp_path, name):
    package = _zip_with_member(tmp_path, name)
    with pytest.raises(ValueError, match="个人配置包"):
        inspect_personal_config_package(package)
```

Run: `python -m pytest tests/test_personal_config_package.py -v`

Expected: first run FAIL, then PASS after validation is complete.

- [ ] **Step 6: Commit Task 1**

Run: `git add app/personal_config_package.py tests/test_personal_config_package.py && git commit -m "feat: add personal config package archive"`

### Task 2: 可恢复安装

**Files:**

- Modify: `app/personal_config_package.py`
- Modify: `tests/test_personal_config_package.py`

**Interfaces:**

- Produces: `install_personal_config_package(package_path: Path, *, data_dir: Path = DATA_DIR, timestamp: str | None = None) -> dict[str, Path]`.

- [ ] **Step 1: Write a failing restore-and-backup test**

```python
def test_install_replaces_data_after_backup(tmp_path):
    source = _make_data(tmp_path / "source", key="sk-new", profile="新方案", cookie=b"new")
    target = _make_data(tmp_path / "target", key="sk-old", profile="旧方案", cookie=b"old")
    package = export_personal_config_package(tmp_path / "mine.novelvideoconfig", data_dir=source)
    result = install_personal_config_package(package, data_dir=target, timestamp="20261009_120000")
    assert "sk-new" in (target / "settings.json").read_text(encoding="utf-8")
    assert (target / "profiles" / "新方案.json").exists()
    assert (target / "chrome_debug_profiles" / "Account 1" / "Cookies").read_bytes() == b"new"
    assert "sk-old" in (result["backup_dir"] / "settings.json").read_text(encoding="utf-8")
```

- [ ] **Step 2: Verify it fails**

Run: `python -m pytest tests/test_personal_config_package.py::test_install_replaces_data_after_backup -v`

Expected: FAIL because the install function does not exist.

- [ ] **Step 3: Implement prevalidated staged replacement**

```python
def install_personal_config_package(package_path: Path, *, data_dir: Path = DATA_DIR, timestamp: str | None = None) -> dict[str, Path]:
    info = inspect_personal_config_package(package_path)
    # Extract verified members to staging, back up all present targets, replace them with rollback.
    ...
```

Call inspection before backup. Copy old paths with `copy2`/`copytree`. Rename old targets to rollback siblings before moving staged data into place; if a later move fails, restore each renamed original and raise.

- [ ] **Step 4: Verify install passes**

Run: `python -m pytest tests/test_personal_config_package.py::test_install_replaces_data_after_backup -v`

Expected: PASS.

- [ ] **Step 5: Test non-mutation on bad data**

```python
def test_invalid_package_leaves_target_and_creates_no_backup(tmp_path):
    target = _make_data(tmp_path / "target", key="sk-old", profile="旧方案", cookie=b"old")
    bad = tmp_path / "bad.novelvideoconfig"; bad.write_bytes(b"not a zip")
    with pytest.raises(ValueError, match="个人配置包"):
        install_personal_config_package(bad, data_dir=target)
    assert "sk-old" in (target / "settings.json").read_text(encoding="utf-8")
    assert not (target / "backups").exists()
```

Run: `python -m pytest tests/test_personal_config_package.py -v`

Expected: PASS.

- [ ] **Step 6: Commit Task 2**

Run: `git add app/personal_config_package.py tests/test_personal_config_package.py && git commit -m "feat: restore personal config packages safely"`

### Task 3: GUI 右键与参数导入

**Files:**

- Modify: `app/gui.py:1784-1802, 2614-2707, 9065-9072`
- Modify: `tests/test_preliminary_packages.py`

**Interfaces:**

- Produces: `_export_personal_config()`, `_import_personal_config(path: Path | None = None)`, and `main(argv: list[str] | None = None)`.

- [ ] **Step 1: Write the failing non-display GUI test**

```python
def test_gui_import_installs_selected_package_after_confirmation(monkeypatch, tmp_path):
    app, package, calls = object.__new__(gui.PipelineGUI), tmp_path / "mine.novelvideoconfig", []
    monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **_: str(package))
    monkeypatch.setattr(gui.messagebox, "askyesno", lambda *_a, **_k: True)
    monkeypatch.setattr(gui.personal_config_package, "inspect_personal_config_package", lambda _: {"profile_count": 2})
    monkeypatch.setattr(gui.personal_config_package, "install_personal_config_package", lambda p: calls.append(p) or {"backup_dir": tmp_path})
    monkeypatch.setattr(gui.messagebox, "showinfo", lambda *_a, **_k: None)
    app._import_personal_config()
    assert calls == [package]
```

- [ ] **Step 2: Verify it fails**

Run: `python -m pytest tests/test_preliminary_packages.py::test_gui_import_installs_selected_package_after_confirmation -v`

Expected: FAIL because `_import_personal_config` does not exist.

- [ ] **Step 3: Implement the GUI flow**

Add a `tk.Menu(profile_box, tearoff=False)` with export/import commands and bind `<Button-3>` to the configuration box and its controls. The import command chooses `*.novelvideoconfig` when no path is passed, inspects first, warns that API Key and browser logins will be installed, asks confirmation, installs, reloads `config`, refreshes the form and asks the user to restart before browser upload. `main(argv)` validates the first argument’s suffix and schedules the same method through `root.after(0, ...)`.

- [ ] **Step 4: Verify GUI tests pass**

Run: `python -m pytest tests/test_preliminary_packages.py -v`

Expected: PASS.

- [ ] **Step 5: Commit Task 3**

Run: `git add app/gui.py tests/test_preliminary_packages.py && git commit -m "feat: import personal config from GUI"`

### Task 4: Windows 双击关联

**Files:**

- Create: `scripts/register_personal_config_windows.py`
- Create: `tests/test_register_personal_config_windows.py`
- Modify: `启动.bat`
- Modify: `scripts/start_gui_windows.bat`

**Interfaces:**

- Produces: `build_open_command(launcher: Path) -> str` and `register_file_association(launcher: Path) -> None`.

- [ ] **Step 1: Write a failing association command test**

```python
def test_open_command_runs_launcher_with_clicked_file():
    command = registration.build_open_command(Path(r"C:\Novel Pipeline\启动.bat"))
    assert "启动.bat" in command and "%1" in command and "cmd.exe" in command.lower()
```

- [ ] **Step 2: Verify it fails**

Run: `python -m pytest tests/test_register_personal_config_windows.py::test_open_command_runs_launcher_with_clicked_file -v`

Expected: FAIL because the registration script does not exist.

- [ ] **Step 3: Implement registration and forwarding**

Use `winreg.CreateKey` for `HKCU\\Software\\Classes\\.novelvideoconfig` and `HKCU\\Software\\Classes\\NovelVideoPipeline.PersonalConfig\\shell\\open\\command`; non-Windows returns without action. Change the root batch to call the lower script with `%*`. After venv checks, the lower script invokes the registrar with the absolute root `启动.bat`, then runs `python -m app.gui %*`. Do not emit keys, package contents or package paths to logs.

- [ ] **Step 4: Verify registration tests pass**

Run: `python -m pytest tests/test_register_personal_config_windows.py -v`

Expected: PASS.

- [ ] **Step 5: Commit Task 4**

Run: `git add scripts/register_personal_config_windows.py tests/test_register_personal_config_windows.py 启动.bat scripts/start_gui_windows.bat && git commit -m "feat: open personal config packages on Windows"`

### Task 5: 文档与验证

**Files:**

- Modify: `README.md`

- [ ] **Step 1: Document the migration flow**

Document right-click export, private transfer of `.novelvideoconfig`, double-click/right-click import on the new PC, its API Key/browser-login sensitivity, the timestamped backup path, and GUI restart before uploading.

- [ ] **Step 2: Run focused tests**

Run: `python -m pytest tests/test_personal_config_package.py tests/test_register_personal_config_windows.py tests/test_preliminary_packages.py -v`

Expected: PASS.

- [ ] **Step 3: Run repository validation**

Run: `python3 -m py_compile app/config.py app/gui.py app/pipeline_runner.py app/upload.py app/vendor/stage5_upload_browser.py app/youtube_ad_suitability.py app/updater.py app/update_tab.py scripts/apply_update.py scripts/build_release_package.py app/personal_config_package.py scripts/register_personal_config_windows.py`

Run: `python3 -m compileall app`

Run: `python3 -c "from app import upload; mod=upload._load(); print(mod.__name__, hasattr(mod, 'upload_via_browser'), hasattr(mod, '_select_file_with_playwright')); from app.config import config; print(config.get('settings_schema_version'), config.get('browser_chrome_profile')); from app.utils.secrets import redact_secret_text; print(redact_secret_text('Bearer sk-example1234567890'))"`

Expected: all commands exit 0 and the sample secret is masked.

- [ ] **Step 4: Review and commit docs**

Run: `git diff --check; git status --short`

Expected: no whitespace errors; do not stage pre-existing `.pytest-tmp-*` folders.

Run: `git add README.md && git commit -m "docs: explain personal config migration"`
