"""Convert inline Japanese furigana without mutating the saved source text."""

from __future__ import annotations

import re


_JAPANESE_WORD = r"[\u3400-\u9fff々〆ヶ][\u3040-\u30ff\u3400-\u9fff々〆ヶー]*?"
_KANA_READING = r"[ぁ-ゖァ-ヺー・]+"
_FURIGANA_RE = re.compile(
    rf"(?P<written>{_JAPANESE_WORD})[（(](?P<reading>{_KANA_READING})[）)]"
)
_STANDALONE_KANA_ANNOTATION_RE = re.compile(
    r"(?P<written>[ぁ-ゖァ-ヺー])[（(](?P<reading>わ)[）)]"
)
_TTS_BRACKET_AND_QUOTE_RE = re.compile(r"[（）()\[\]［］【】{}｛｝「」『』\"'“”‘’]")
_TTS_DASH_RE = re.compile(r"[—―－-]+")


def _normalize_standalone_kana_annotations(text: str, *, tts: bool) -> str:
    """Keep literal kana unless ``は（わ）`` explicitly marks its spoken particle."""
    def replace(match: re.Match) -> str:
        written = match.group("written")
        reading = match.group("reading")
        if tts and written == "は" and reading == "わ":
            return reading
        return written

    return _STANDALONE_KANA_ANNOTATION_RE.sub(replace, str(text or ""))


def subtitle_display_text(text: str) -> str:
    """Hide only valid ``word（kana）`` annotations from subtitle source text."""
    value = _normalize_standalone_kana_annotations(text, tts=False)
    return _FURIGANA_RE.sub(lambda match: match.group("written"), value)


def marketing_display_text(text: str) -> str:
    """Keep written Japanese while removing inline readings for marketing text."""
    value = _normalize_standalone_kana_annotations(text, tts=False)
    return _FURIGANA_RE.sub(lambda match: match.group("written"), value)


def has_inline_furigana(text: str) -> bool:
    """Return whether text contains at least one supported Japanese annotation."""
    value = str(text or "")
    return (
        _STANDALONE_KANA_ANNOTATION_RE.search(value) is not None
        or _FURIGANA_RE.search(value) is not None
    )


def tts_narration_text(text: str) -> str:
    """Replace inline furigana, then remove TTS-hostile symbols for every provider."""
    value = _normalize_standalone_kana_annotations(text, tts=True)
    value = _FURIGANA_RE.sub(lambda match: match.group("reading"), value)
    value = _TTS_DASH_RE.sub("，", value)
    value = _TTS_BRACKET_AND_QUOTE_RE.sub("", value)
    value = re.sub(r"[，,]{2,}", "，", value)
    return value.strip()
