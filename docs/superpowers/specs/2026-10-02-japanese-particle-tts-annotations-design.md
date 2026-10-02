# Japanese Particle TTS Annotations Design

## Goal

Allow AI-rewritten Japanese narration to mark the three particles with non-literal
pronunciations as standalone inline annotations: `は（わ）`, `へ（え）`, and
`を（お）`.  TTS receives the readings while saved narration text, subtitles,
marketing text, and all other display text retain the written particles.

## Scope

`app.text_annotations` already derives provider-neutral TTS narration from
inline Japanese readings.  Extend that parsing path only.  The change does not
add automatic Japanese grammatical analysis, modify dictionaries, or alter
existing whole-word annotations such as `彼（かれ）`.

## Behavior

| Input | TTS narration | Display / subtitles |
| --- | --- | --- |
| `彼は（わ）来た。` | `彼わ来た。` | `彼は来た。` |
| `学校へ（え）行く。` | `学校え行く。` | `学校へ行く。` |
| `本を（お）読む。` | `本お読む。` | `本を読む。` |
| `花（はな）が咲く。` | `はなが咲く。` | `花が咲く。` |

Only exact written/reading pairs for these three particles are special-cased.
Any other standalone kana parenthetical text keeps the present cleanup behavior;
this prevents ordinary parenthetical content from becoming an unintended TTS
instruction.  Existing full-word Japanese annotations continue to win and are
unchanged.

## Implementation

Add a narrowly scoped particle-annotation regex to `app/text_annotations.py`.
Apply it in both display functions by retaining the written particle, and in
`tts_narration_text` by retaining its declared reading.  Apply it alongside the
existing full-word furigana substitution before generic bracket cleanup.

Add parameterized regression coverage in `tests/test_japanese_furigana.py` for
all three supported particles and for an ordinary full-word annotation.  The
tests will assert the distinct TTS and subtitle outputs directly.

## Operator Use

Append this instruction to the rewrite Skill when desired:

```text
When the Japanese particles は, へ, or を need their normal spoken forms,
write them as は（わ）, へ（え）, or を（お）.  Use this only for grammatical
particles; do not add explanations.
```

Existing jobs need “重做洗稿和配音” after adding that instruction so their
rewritten text and audio are regenerated.

## Validation

Run the focused Japanese annotation tests, then the project safe validation
bundle from `AGENTS.md`.  No real TTS API request is required because the
feature is a deterministic text transformation before provider dispatch.
