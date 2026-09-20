# Avoid Source Filename Copy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a default-on profile setting that keeps imported text filenames out of Japanese titles and cover copy.

**Architecture:** A shared pipeline matcher derives forbidden wording from `status.json` source metadata. Marketing validation and cover planner requests use that matcher; configuration exposes a per-profile switch.

**Tech Stack:** Python, Tkinter, pytest.

## Global Constraints

- The option defaults to enabled and preserves current behavior when disabled.
- It compares the imported TXT filename only, not the task directory or novel title.
- It blocks exact source wording and recognisable consecutive fragments, but permits short shared words.

### Task 1: Matcher and marketing validation

**Files:** `app/pipeline_runner.py`, `tests/test_marketing_contract.py`

- [ ] Write pytest cases for full-match rejection, long-fragment rejection, short-term acceptance, unrelated text acceptance, and disabled compatibility.
- [ ] Run `python -m pytest tests/test_marketing_contract.py -k source_filename_copy -v`; confirm RED.
- [ ] Add a NFKC-normalized filename matcher and apply it to cached, LLM, and fallback marketing candidates; incorporate the option and filename fingerprint into the cache hash.
- [ ] Run the focused pytest selection; confirm GREEN.

### Task 2: Configuration and GUI

**Files:** `app/config.py`, `app/gui.py`, `tests/test_marketing_contract.py`

- [ ] Write a migration/default pytest case for `marketing_avoid_source_filename_copy`.
- [ ] Run `python -m pytest tests/test_marketing_contract.py -k source_filename -v`; confirm RED.
- [ ] Add the default, schema migration, and a Chinese checkbox beside the title prompt setting.
- [ ] Re-run the focused pytest selection; confirm GREEN.

### Task 3: Cover planner guard

**Files:** `app/pipeline_runner.py`, `tests/test_marketing_contract.py`

- [ ] Write tests for a cover-planner source-name instruction and rejected forbidden output.
- [ ] Run the focused pytest selection; confirm RED.
- [ ] Pass the source-name constraint into initial and policy-rewrite cover requests; reject known forbidden typography before image generation and make fallback avoid an offending candidate.
- [ ] Re-run focused tests; confirm GREEN.

### Task 4: Documentation and verification

**Files:** `README.md`, `docs/module_prompt_editing_guide.md`

- [ ] Document the default-on per-profile switch and its scope.
- [ ] Run `python -m pytest tests/test_marketing_contract.py -v`.
- [ ] Run `python -m py_compile app/config.py app/gui.py app/pipeline_runner.py`.
- [ ] Review the diff, stage only feature files, and commit `feat: avoid imported filename in marketing copy`.
