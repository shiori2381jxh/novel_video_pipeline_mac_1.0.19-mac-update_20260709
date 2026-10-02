# Japanese Particle TTS Annotations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let rewritten Japanese use `は（わ）`, `へ（え）`, and `を（お）` as TTS-only particle annotations while retaining written particles for display text.

**Architecture:** Extend `app.text_annotations`, the existing transformation boundary, with an exact-pair particle pattern before existing word-furigana substitution and generic bracket cleanup. Direct pytest coverage protects the text output contract.

**Tech Stack:** Python 3, `re`, pytest.

## Global Constraints

- Do not infer Japanese grammar or rewrite pronunciation dictionaries.
- Support only exact pairs `は（わ）`, `へ（え）`, and `を（お）`, using full-width or half-width parentheses.
- Preserve existing whole-word inline readings and generic parenthesis cleanup.
- Display/subtitle text retains the written particle; `tts_narration_text` uses the declared reading.
- Run the AGENTS.md safe validation bundle after code changes.

---

### Task 1: Add and lock particle annotation behavior

**Files:**
- Modify: `tests/test_japanese_furigana.py`
- Modify: `app/text_annotations.py`

**Interfaces:**
- Consumes: `tts_narration_text(text: str) -> str`; `subtitle_display_text(text: str) -> str`.
- Produces: TTS-only support for the three exact standalone particle annotations.

- [ ] **Step 1: Write the failing test**

Add this test below the existing Japanese-furigana parametrization:

```python
@pytest.mark.parametrize(
    ("source", "expected_tts", "expected_subtitle"),
    [
        ("彼は（わ）来た。", "彼わ来た。", "彼は来た。"),
        ("学校へ(え)行く。", "学校え行く。", "学校へ行く。"),
        ("本を（お）読む。", "本お読む。", "本を読む。"),
    ],
)
def test_japanese_particle_annotations_are_tts_only(source, expected_tts, expected_subtitle):
    assert tts_narration_text(source) == expected_tts
    assert subtitle_display_text(source) == expected_subtitle
```

- [ ] **Step 2: Run the focused test and verify it fails**

Run `python -m pytest tests/test_japanese_furigana.py::test_japanese_particle_annotations_are_tts_only -v`.

Expected: FAIL because generic cleanup produces text such as `彼はわ来た。`.

- [ ] **Step 3: Write minimal implementation**

Define this pattern next to `_FURIGANA_RE`:

```python
_PARTICLE_READING_RE = re.compile(
    r"(?P<written>は|へ|を)[（(](?P<reading>わ|え|お)[）)]"
)
```

In the two display functions, first substitute the pattern with `match.group("written")`, then retain their existing word-furigana substitution. In `tts_narration_text`, first substitute it with `match.group("reading")`, then retain the existing word-furigana, dash, bracket, duplicate-comma, and strip passes.

- [ ] **Step 4: Run the focused test and verify it passes**

Run `python -m pytest tests/test_japanese_furigana.py::test_japanese_particle_annotations_are_tts_only -v`.

Expected: PASS for all three cases.

- [ ] **Step 5: Run the full annotation test module**

Run `python -m pytest tests/test_japanese_furigana.py -v`.

Expected: PASS, including existing word-reading and cleanup coverage.

- [ ] **Step 6: Commit the implementation**

Run `git add app/text_annotations.py tests/test_japanese_furigana.py` then `git commit -m "feat: support standalone Japanese particle TTS readings"`.

### Task 2: Verify the application surface

**Files:**
- Verify: `app/config.py`, `app/gui.py`, `app/pipeline_runner.py`, `app/upload.py`, `app/vendor/stage5_upload_browser.py`, `app/youtube_ad_suitability.py`, `app/updater.py`, `app/update_tab.py`, `scripts/apply_update.py`, `scripts/build_release_package.py`

**Interfaces:**
- Consumes: Task 1's deterministic transformation.
- Produces: compilation and runtime-import evidence for the project.

- [ ] **Step 1: Run the project safe validation bundle**

Run the exact AGENTS.md commands:

```powershell
python3 -m py_compile app/config.py app/gui.py app/pipeline_runner.py app/upload.py app/vendor/stage5_upload_browser.py app/youtube_ad_suitability.py app/updater.py app/update_tab.py scripts/apply_update.py scripts/build_release_package.py
python3 -m compileall app
python3 -c "from app import upload; mod = upload._load(); print(mod.__name__, hasattr(mod, 'upload_via_browser'), hasattr(mod, '_select_file_with_playwright')); from app.config import config; print(config.get('settings_schema_version'), config.get('browser_chrome_profile')); from app.utils.secrets import redact_secret_text; print(redact_secret_text('Bearer sk-example1234567890'))"
```

Expected: every command exits 0 and the last command prints a redacted token.

- [ ] **Step 2: Inspect the final scoped diff**

Run `git diff HEAD~1 --check` and `git status --short`.

Expected: no whitespace errors, and no modification of unrelated pre-existing temporary directories.
