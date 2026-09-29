# BL In-Video Illustration Constraints Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the editable `日语BL推文` profile's long-video illustration prompts depict BL-appropriate adult male characters and exclude female characters.

**Architecture:** This is a configuration-only change. Add matching constraints to the profile's storyboard system instruction and its common image prefix; the existing pipeline already sends both values with every long-video scene request.

**Tech Stack:** JSON configuration; existing Tkinter profile editor and Python pipeline (unchanged).

## Global Constraints

- Modify only `data/profiles/日语BL推文.json`.
- Do not edit Python scripts, global defaults, other profiles, or Short-only prompt fields.
- The constraints must remain visible and editable from the GUI's profile prompt fields.
- Do not invent romantic events; frame only source-supported male-male relationships or emotional tension.

---

### Task 1: Update the editable BL long-video prompts

**Files:**
- Modify: `data/profiles/日语BL推文.json` (`llm_storyboard_prompt`, `llm_image_prompt_prefix`)
- Test: `data/profiles/日语BL推文.json` parsed as JSON and inspected read-only

**Interfaces:**
- Consumes: Existing profile keys `llm_storyboard_prompt` and `llm_image_prompt_prefix`, loaded by the current profile editor and pipeline.
- Produces: Two explicit English constraints preserved in the editable JSON profile.

- [ ] **Step 1: Inspect the current two editable prompt values**

Run:

```powershell
$profile = Get-Content -Raw -LiteralPath 'data/profiles/日语BL推文.json' | ConvertFrom-Json
$profile.llm_storyboard_prompt
$profile.llm_image_prompt_prefix
```

Expected: Both values are non-empty long-video prompt strings, with no BL-specific adult-men-only and no-female-character constraint.

- [ ] **Step 2: Update only the two prompt fields**

Set `llm_storyboard_prompt` to include this complete constraint sentence before its output-format instruction:

```text
For this BL profile, when people are visible depict adult men only; keep the visible relationship and emotional tension consistent with source-supported male-male romance, and never depict women, girls, or feminine-presenting characters.
```

Append this complete sentence to `llm_image_prompt_prefix`:

```text
BL subject constraint: adult men only; no women, girls, female characters, or feminine-presenting characters.
```

Do not modify any other JSON key or value.

- [ ] **Step 3: Validate the configuration-only result**

Run:

```powershell
$profile = Get-Content -Raw -LiteralPath 'data/profiles/日语BL推文.json' | ConvertFrom-Json
$storyboard = $profile.llm_storyboard_prompt
$prefix = $profile.llm_image_prompt_prefix
if ($storyboard -notmatch 'adult men only' -or $storyboard -notmatch 'never depict women, girls' -or $prefix -notmatch 'adult men only' -or $prefix -notmatch 'no women, girls, female characters') { throw 'BL prompt constraint is incomplete.' }
git diff --check
```

Expected: The JSON parses, all four required phrases are present, and `git diff --check` produces no output.

- [ ] **Step 4: Inspect the scoped diff**

Run:

```powershell
git diff -- 'data/profiles/日语BL推文.json'
```

Expected: Only `llm_storyboard_prompt` and `llm_image_prompt_prefix` have changed; no scripts or unrelated profile values appear.

- [ ] **Step 5: Commit the configuration change**

```powershell
git add -- 'data/profiles/日语BL推文.json'
git commit -m 'fix: constrain BL in-video illustrations'
```
