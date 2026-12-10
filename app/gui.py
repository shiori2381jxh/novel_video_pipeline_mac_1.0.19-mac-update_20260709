"""Desktop production GUI for the novel video pipeline."""
from __future__ import annotations

import re
import json
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import unicodedata
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
from tkinter import font as tkfont
from zoneinfo import ZoneInfo

try:
    from app.dependency_manager import ensure_dependencies, report_to_lines

    _DEPENDENCY_STARTUP_REPORT = ensure_dependencies(scope="core")
except Exception as exc:
    ensure_dependencies = None  # type: ignore[assignment]
    report_to_lines = None  # type: ignore[assignment]
    _DEPENDENCY_STARTUP_REPORT = {
        "ok": False,
        "summary": f"核心依赖检测失败：{exc}",
        "logs": [f"[依赖检测] 核心依赖检测失败：{exc}"],
    }

from app import pipeline_runner as pr
from app import upload as browser_upload
from app import script_publish_scheduler as publish_scheduler
from app import youtube_schedule_queue
from app import personal_config_package
from app.api_probe import probe_image, probe_llm, probe_tts
from app.autotune import run_startup_autotune
from app.config import DATA_DIR, config, marketing_contract
from app.config import API_KEY_FIELDS
from app.version import VERSION
from app.backends.tts import (
    EDGE_MULTI_VOICES,
    VOXCPM_DEFAULT_MODEL,
    VOICEVOX_FREQUENT_VOICES,
    discover_edge_voices,
    edge_voice_choices,
    preferred_available_edge_voice,
    voxcpm_voice_choices,
    voxcpm_voice_display,
)
from app.utils.secrets import clean_api_key, redact_secret_text
from app.tts_audition import AUDITION_ROOT, generate_audition


IMPORT_DIR = DATA_DIR / "imports"
UI_FONT = "PingFang SC" if sys.platform == "darwin" else "Microsoft YaHei UI"
MONO_FONT = "Menlo" if sys.platform == "darwin" else "Consolas"
UI_FONT_SIZE = 12
UI_SMALL_FONT_SIZE = 11
UI_HEADING_FONT_SIZE = 13


def _mousewheel_units(delta: int, platform: str) -> int:
    """Translate Tk mouse-wheel deltas into canvas scroll units."""
    if not delta:
        return 0
    units = -delta if platform == "darwin" else -int(delta / 120)
    return units or (-1 if delta > 0 else 1)


class CollapsibleSection(ttk.Frame):
    """A titled ttk section whose content can be hidden without being reset."""

    def __init__(self, parent, *, title, expanded=False, on_layout_changed=None):
        super().__init__(parent)
        self.expanded = bool(expanded)
        self._on_layout_changed = on_layout_changed

        header = ttk.Frame(self, relief=tk.RIDGE, borderwidth=1, padding=(9, 5))
        header.pack(fill=tk.X)
        label = ttk.Label(
            header,
            text=title,
            font=(UI_FONT, UI_HEADING_FONT_SIZE, "bold"),
            cursor="hand2",
        )
        label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.arrow = ttk.Label(
            header,
            text="▼" if self.expanded else "▶",
            width=3,
            anchor=tk.CENTER,
            cursor="hand2",
        )
        self.arrow.pack(side=tk.RIGHT)
        self.content = ttk.Frame(self, padding=(8, 4, 4, 4))

        for widget in (header, label, self.arrow):
            widget.bind("<Button-1>", self.toggle)
        if self.expanded:
            self.content.pack(fill=tk.X)

    def toggle(self, _event=None):
        self.expanded = not self.expanded
        if self.expanded:
            self.content.pack(fill=tk.X)
            self.arrow.configure(text="▼")
        else:
            self.content.pack_forget()
            self.arrow.configure(text="▶")
        if self._on_layout_changed is not None:
            self.after_idle(self._on_layout_changed)
        return "break"

# The fields remain editable so OpenAI-compatible relays can use a private
# model name.  These choices are the maintained, production-oriented presets.
TEXT_MODEL_OPTIONS = [
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gpt-5-mini",
    "gpt-5-nano",
    "deepseek-chat",
    "qwen-plus",
]
IMAGE_MODEL_OPTIONS = ["gpt-image-2"]

_DICTIONARY_SUFFIX_RE = re.compile(
    r"(?:[\s_.\-—－]*"
    r"(?:tts[\s_.\-—－]*)?"
    r"(?:读音词典|讀音詞典|发音词典|發音詞典|注音词典|注音詞典|词典|詞典|"
    r"読み方辞書|読み辞書|発音辞書|ふりがな辞書|辞書|"
    r"pronunciation(?:[\s_.\-—－]*dictionary)?|dictionary)"
    r")+$",
    re.I,
)
_TEXT_SUFFIX_RE = re.compile(
    r"(?:[\s_.\-—－]*"
    r"(?:最终文本|最終文本|最終テキスト|完成文本|完成稿|最终稿|最終稿|正文文本|正文|原文|本文|朗读文本|朗讀文本|"
    r"日语文本|日語文本|日本語テキスト|日语|日語|日本語|text)"
    r")+$",
    re.I,
)

# The picker shows the same stable numbers used by the generated audition
# files (01_zh-CN-XiaoxiaoNeural.mp3, etc.).  Settings and TTS backends must
# always receive the actual provider voice ID without that display-only prefix.
_TTS_VOICE_DISPLAY_PREFIX_RE = re.compile(r"^\d{2,3}_")


def _tts_voice_id(value: object) -> str:
    """Return a provider voice ID from a numbered GUI display value."""
    return _TTS_VOICE_DISPLAY_PREFIX_RE.sub("", str(value or "").strip())


def _numbered_tts_voice_choices(voices: list[str]) -> list[str]:
    """Label voice choices with stable, human-selectable audition numbers."""
    clean = list(dict.fromkeys(_tts_voice_id(voice) for voice in voices if _tts_voice_id(voice)))
    # Keep 01–20 exactly aligned with the existing audition filenames even
    # when online detection appends hundreds of additional Edge voices.
    return [f"{index:02d}_{voice}" for index, voice in enumerate(clean, start=1)]


def _tts_voice_display_value(voice: object, displayed_choices: list[str]) -> str:
    """Find the numbered label for a stored/provider voice ID."""
    raw = _tts_voice_id(voice)
    for choice in displayed_choices:
        if _tts_voice_id(choice) == raw:
            return choice
    return raw


def _normalized_batch_pair_key(path: str | Path) -> str:
    """Normalize body/dictionary filename suffixes to the same work key."""
    value = unicodedata.normalize("NFKC", Path(path).stem).strip()
    previous = None
    while value and value != previous:
        previous = value
        value = _DICTIONARY_SUFFIX_RE.sub("", value).strip()
        value = _TEXT_SUFFIX_RE.sub("", value).strip()
    return re.sub(r"[\W_]+", "", value, flags=re.UNICODE).casefold()


def _is_pronunciation_dictionary_filename(path: str | Path) -> bool:
    stem = unicodedata.normalize("NFKC", Path(path).stem).strip()
    return bool(_DICTIONARY_SUFFIX_RE.search(stem))


def _match_batch_texts_and_dictionaries(paths: list[str | Path]) -> dict:
    unique_paths = list(dict.fromkeys(Path(path).expanduser() for path in paths))
    dictionaries = [path for path in unique_paths if _is_pronunciation_dictionary_filename(path)]
    texts = [path for path in unique_paths if path not in dictionaries]
    dictionaries_by_key: dict[str, list[Path]] = {}
    for path in dictionaries:
        dictionaries_by_key.setdefault(_normalized_batch_pair_key(path), []).append(path)

    pairs: list[tuple[Path, Path]] = []
    unmatched_texts: list[Path] = []
    ambiguous_texts: list[tuple[Path, list[Path]]] = []
    used_dictionaries: set[Path] = set()
    for text_path in texts:
        candidates = dictionaries_by_key.get(_normalized_batch_pair_key(text_path), [])
        if len(candidates) == 1:
            pairs.append((text_path, candidates[0]))
            used_dictionaries.add(candidates[0])
        elif len(candidates) > 1:
            ambiguous_texts.append((text_path, candidates))
        else:
            unmatched_texts.append(text_path)
    return {
        "pairs": pairs,
        "texts": texts,
        "dictionaries": dictionaries,
        "unmatched_texts": unmatched_texts,
        "ambiguous_texts": ambiguous_texts,
        "unused_dictionaries": [path for path in dictionaries if path not in used_dictionaries],
    }


def _match_import_files(paths: list[str | Path], *, pair_within_parent: bool = False) -> dict:
    """Classify one multi-file import and pair body, MP3, and dictionary by name."""
    unique_paths = list(dict.fromkeys(Path(path).expanduser() for path in paths))
    txt_paths = [path for path in unique_paths if path.suffix.lower() == ".txt"]
    audio_paths = [path for path in unique_paths if path.suffix.lower() == ".mp3"]
    unsupported = [path for path in unique_paths if path not in txt_paths and path not in audio_paths]
    dictionary_paths = [path for path in txt_paths if _is_pronunciation_dictionary_filename(path)]
    text_paths = [path for path in txt_paths if path not in dictionary_paths]

    def by_key(items: list[Path]) -> dict[object, list[Path]]:
        result: dict[object, list[Path]] = {}
        for item in items:
            key: object = _normalized_batch_pair_key(item)
            if pair_within_parent:
                key = (str(item.parent.resolve(strict=False)), key)
            result.setdefault(key, []).append(item)
        return result

    audio_by_key = by_key(audio_paths)
    dictionary_by_key = by_key(dictionary_paths)
    pairs = []
    used_audio: set[Path] = set()
    used_dictionary: set[Path] = set()
    ambiguous: list[tuple[Path, str, list[Path]]] = []
    for text_path in text_paths:
        key: object = _normalized_batch_pair_key(text_path)
        if pair_within_parent:
            key = (str(text_path.parent.resolve(strict=False)), key)
        audio_candidates = audio_by_key.get(key, [])
        dictionary_candidates = dictionary_by_key.get(key, [])
        if len(audio_candidates) > 1:
            ambiguous.append((text_path, "MP3", audio_candidates))
            continue
        if len(dictionary_candidates) > 1:
            ambiguous.append((text_path, "词典", dictionary_candidates))
            continue
        audio_path = audio_candidates[0] if audio_candidates else None
        dictionary_path = dictionary_candidates[0] if dictionary_candidates else None
        if audio_path:
            used_audio.add(audio_path)
        if dictionary_path:
            used_dictionary.add(dictionary_path)
        pairs.append((text_path, audio_path, dictionary_path))
    return {
        "pairs": pairs,
        "ambiguous": ambiguous,
        "unused_audio": [path for path in audio_paths if path not in used_audio],
        "unused_dictionaries": [path for path in dictionary_paths if path not in used_dictionary],
        "unsupported": unsupported,
    }


def _split_preliminary_package_imports(paths: list[Path]) -> tuple[list[dict], list[Path]]:
    """Separate validated preliminary packages from ordinary import inputs."""
    packages: list[dict] = []
    remaining: list[Path] = []
    for path in paths:
        if path.is_dir() and (path / pr.PRELIMINARY_PACKAGE_MANIFEST).is_file():
            packages.append(pr.read_preliminary_package(path))
        else:
            remaining.append(path)
    return packages, remaining


def _choose_import_files_and_folders() -> list[Path]:
    """Open one macOS panel that accepts files, folders, or a mixture of both."""
    if sys.platform == "darwin":
        script = r'''
ObjC.import('AppKit');
(function () {
    var app = $.NSApplication.sharedApplication;
    // This panel is hosted by the short-lived osascript process rather than
    // the Tk process.  Accessory apps and a manually forced normal window
    // level can leave it behind the main window on macOS, so let AppKit make
    // this a normal foreground modal panel and manage its level itself.
    app.setActivationPolicy($.NSApplicationActivationPolicyRegular);
    app.activateIgnoringOtherApps(true);
    var panel = $.NSOpenPanel.openPanel;
    panel.canChooseFiles = true;
    panel.canChooseDirectories = true;
    panel.allowsMultipleSelection = true;
    panel.resolvesAliases = true;
    panel.message = '选择小说 TXT、同名 MP3、读音词典或包含它们的文件夹';
    panel.prompt = '导入';
    panel.center;
    var response = panel.runModal;
    if (response != $.NSModalResponseOK) return '';
    var urls = panel.URLs;
    var paths = [];
    for (var i = 0; i < urls.count; i++) {
        paths.push(ObjC.unwrap(urls.objectAtIndex(i).path));
    }
    return paths.join('\n');
})()
'''
        try:
            result = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", script],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            result = None
        if result is not None:
            if result.returncode == 0:
                return [Path(line).expanduser() for line in result.stdout.splitlines() if line.strip()]
            error = str(result.stderr or "")
            if "User canceled" in error or "(-128)" in error:
                return []

    selected = filedialog.askopenfilenames(
        title="选择正文 TXT、同名 MP3 或读音词典",
        filetypes=[("Supported files", ("*.txt", "*.mp3")), ("All files", "*.*")],
    )
    return [Path(path).expanduser() for path in selected]


def _choose_import_folders() -> list[Path]:
    """Choose one or more folders on macOS, with a single-folder fallback elsewhere."""
    if sys.platform == "darwin":
        script = [
            'set chosenFolders to choose folder with prompt "选择一个或多个包含小说 TXT 的文件夹" with multiple selections allowed',
            "set chosenPaths to {}",
            "repeat with chosenFolder in chosenFolders",
            "set end of chosenPaths to POSIX path of chosenFolder",
            "end repeat",
            "set AppleScript's text item delimiters to linefeed",
            "return chosenPaths as text",
        ]
        command = ["osascript"]
        for line in script:
            command.extend(["-e", line])
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
        except OSError:
            result = None
        if result is not None:
            if result.returncode == 0:
                return [Path(line).expanduser() for line in result.stdout.splitlines() if line.strip()]
            error = str(result.stderr or "")
            if "(-128)" in error or "User canceled" in error or "用户已取消" in error:
                return []

    selected = filedialog.askdirectory(title="选择包含小说 TXT 的文件夹")
    return [Path(selected).expanduser()] if selected else []


def _remove_nested_import_folders(folders: list[Path]) -> tuple[list[Path], int]:
    """Avoid importing the same files twice when both a parent and its child are selected."""
    unique: list[Path] = []
    for folder in folders:
        try:
            normalized = folder.resolve()
        except OSError:
            normalized = folder.absolute()
        if normalized not in unique:
            unique.append(normalized)

    retained = [
        folder for folder in unique
        if not any(folder != other and folder.is_relative_to(other) for other in unique)
    ]
    return retained, len(unique) - len(retained)


class _TextValue:
    def __init__(self, widget: tk.Text):
        self.widget = widget

    def get(self) -> str:
        return self.widget.get("1.0", tk.END).strip()

    def set(self, value: str):
        self.widget.delete("1.0", tk.END)
        self.widget.insert("1.0", str(value or ""))


def _safe_name(value: str, fallback: str = "article") -> str:
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value or "").strip())
    text = re.sub(r"\s+", " ", text).strip(" .")
    return (text[:80].rstrip(" .") or fallback)


def _save_import_text(title: str, text: str) -> Path:
    IMPORT_DIR.mkdir(parents=True, exist_ok=True)
    name = _safe_name(title or next((x.strip() for x in text.splitlines() if x.strip()), ""), "article")
    path = IMPORT_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_{name}.txt"
    path.write_text(text.strip(), encoding="utf-8")
    return path


def _upload_profile_names() -> list[str]:
    return [profile["name"] for profile in _parse_upload_profiles()]


def _profile_bool(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"0", "false", "no", "off", "disabled", "关闭", "停用"}:
        return False
    if text in {"1", "true", "yes", "on", "enabled", "开启", "启用"}:
        return True
    return default


def _profile_int(value, default: int) -> int:
    try:
        return int(float(value))
    except Exception:
        return default


def _normalize_profile_flow(value: str) -> str:
    text = str(value or "").strip().lower()
    if "full" in text or "完整" in text or "创收" in text:
        return "full"
    return "simple"


def _normalize_upload_profile(profile: dict | None, index: int = 0) -> dict:
    profile = profile if isinstance(profile, dict) else {}
    profile_name = str(profile.get("name") or f"上传频道{index + 1}").strip() or f"上传频道{index + 1}"
    chrome_profile = str(profile.get("chrome_profile") or config.get("browser_chrome_profile", "Default") or "Default").strip() or "Default"
    try:
        from app.youtube_channel_bindings import get_binding
        saved_binding = get_binding(chrome_profile, profile_name)
    except Exception:
        saved_binding = {}
    visibility = str(profile.get("visibility") or config.get("youtube_visibility", "PRIVATE") or "PRIVATE").strip().upper()
    if visibility not in {"PRIVATE", "UNLISTED", "PUBLIC"}:
        visibility = "PRIVATE"
    publish_mode = str(profile.get("publish_mode") or config.get("youtube_publish_mode", "immediate") or "immediate").strip().lower()
    if publish_mode not in {"immediate", "youtube", "script"}:
        publish_mode = "youtube" if _profile_bool(profile.get("youtube_schedule_enabled"), False) else "immediate"
    return {
        "name": profile_name,
        "enabled": _profile_bool(profile.get("enabled"), True),
        "chrome_profile": chrome_profile,
        "youtube_channel_id": str(profile.get("youtube_channel_id") or saved_binding.get("channel_id") or "").strip(),
        "youtube_channel_name": str(profile.get("youtube_channel_name") or saved_binding.get("channel_name") or profile_name).strip(),
        "flow": _normalize_profile_flow(str(profile.get("flow") or config.get("browser_flow", "simple"))),
        "visibility": visibility,
        "upload_policy": str(profile.get("upload_policy") or config.get("browser_upload_policy", "BTRA") or "BTRA").strip() or "BTRA",
        "ad_interval": _profile_int(profile.get("ad_interval") or config.get("browser_ad_interval", 60), 60),
        "ad_start": _profile_int(profile.get("ad_start") or config.get("browser_ad_start", 0), 0),
        "title_template": str(profile.get("title_template") or ""),
        "description": str(profile.get("description") or ""),
        "ad_suitability_template": profile.get("ad_suitability_template") or "",
        "publish_mode": publish_mode,
        "youtube_schedule_date": str(profile.get("youtube_schedule_date") or config.get("youtube_schedule_date", "") or ""),
        "youtube_schedule_time": str(profile.get("youtube_schedule_time") or config.get("youtube_schedule_time", "18:00") or "18:00"),
        "youtube_schedule_timezone": str(profile.get("youtube_schedule_timezone") or config.get("youtube_schedule_timezone", "Asia/Tokyo") or "Asia/Tokyo"),
        "script_schedule_first_date": str(profile.get("script_schedule_first_date") or config.get("script_schedule_first_date", "") or ""),
        "script_schedule_time": str(profile.get("script_schedule_time") or config.get("script_schedule_time", "18:00") or "18:00"),
        "script_schedule_interval_hours": _profile_int(profile.get("script_schedule_interval_hours") or config.get("script_schedule_interval_hours", 24), 24),
        "script_schedule_timezone": str(profile.get("script_schedule_timezone") or config.get("script_schedule_timezone", "Asia/Tokyo") or "Asia/Tokyo"),
        "script_schedule_missed_action": str(profile.get("script_schedule_missed_action") or config.get("script_schedule_missed_action", "next_slot") or "next_slot"),
        "script_schedule_unfinished_action": str(profile.get("script_schedule_unfinished_action") or config.get("script_schedule_unfinished_action", "next_slot") or "next_slot"),
        "script_manual_queue": _profile_bool(profile.get("script_manual_queue"), False),
    }


def _parse_upload_profiles(raw: str | None = None) -> list[dict]:
    try:
        profiles = json.loads(str(raw if raw is not None else config.get("browser_profiles", "[]") or "[]"))
    except Exception:
        profiles = []
    rows = [_normalize_upload_profile(p, idx) for idx, p in enumerate(profiles) if isinstance(p, dict)]
    if rows:
        return rows
    return [
        _normalize_upload_profile({"name": "无创收精简流程", "flow": "simple", "visibility": "PUBLIC"}, 0),
        _normalize_upload_profile({"name": "完整创收流程", "flow": "full", "visibility": "PUBLIC"}, 1),
    ]


def _upload_ad_template_to_text(value) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except Exception:
        return text


def _upload_ad_template_from_text(text: str):
    text = str(text or "").strip()
    if not text:
        return ""
    try:
        return json.loads(text)
    except Exception:
        return text


UPLOAD_VISIBILITY_LABELS = {
    "PRIVATE": "PRIVATE 私享",
    "UNLISTED": "UNLISTED 不公开链接",
    "PUBLIC": "PUBLIC 公开",
}
UPLOAD_VISIBILITY_VALUES = {label: value for value, label in UPLOAD_VISIBILITY_LABELS.items()}


def _split_numeric_date(value: str, fallback: datetime | None = None) -> tuple[str, str, str]:
    fallback = fallback or (datetime.now() + timedelta(days=1))
    match = re.fullmatch(r"\s*(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D*\s*", str(value or ""))
    if not match:
        return str(fallback.year), str(fallback.month), str(fallback.day)
    return match.group(1), str(int(match.group(2))), str(int(match.group(3)))


def _split_numeric_time(value: str, fallback_hour: int = 18) -> tuple[str, str]:
    match = re.fullmatch(r"\s*(\d{1,2})(?:\D+(\d{1,2}))?\s*", str(value or ""))
    if not match:
        return str(fallback_hour), "0"
    return str(int(match.group(1))), str(int(match.group(2) or 0))


def _future_numeric_date_parts(value: str) -> tuple[str, str, str]:
    fallback = datetime.now() + timedelta(days=1)
    year, month, day = _split_numeric_date(value, fallback)
    try:
        if datetime(int(year), int(month), int(day)).date() < datetime.now().date():
            return str(fallback.year), str(fallback.month), str(fallback.day)
    except ValueError:
        return str(fallback.year), str(fallback.month), str(fallback.day)
    return year, month, day


def _datetime_from_numeric_parts(year: str, month: str, day: str, hour: str, minute: str) -> datetime:
    values = (year, month, day, hour, minute)
    if not all(str(value).strip().isdigit() for value in values):
        raise ValueError("年、月、日、时、分都只能填写数字。")
    try:
        return datetime(*(int(value) for value in values))
    except ValueError as exc:
        raise ValueError("日期或时间不存在，请检查年、月、日、时、分。") from exc


def ab_test_confirmation_line(enabled: bool) -> str:
    return "标题 A/B 测试：开启（提交 3 个候选标题）\n" if enabled else ""


def make_schedule_choice(result: dict[str, object]) -> tuple[list[datetime], str, str, str, list[str], str, bool, int, bool] | None:
    values = result.get("values")
    configuration_name = result.get("configuration_name")
    profile_name = result.get("profile_name")
    channel_account = result.get("channel_account")
    if not isinstance(values, list) or not isinstance(configuration_name, str) or not isinstance(profile_name, str) or not isinstance(channel_account, str):
        return None
    ordered_ids = result.get("job_ids")
    if not isinstance(ordered_ids, list):
        return None
    primary_page = str(result.get("primary_page") or "main")
    publish_together = bool(result.get("publish_together", False))
    try:
        short_offset = int(result.get("short_offset", -5))
    except (TypeError, ValueError):
        short_offset = -5
    return (
        values, configuration_name, profile_name, channel_account,
        [str(job_id) for job_id in ordered_ids], primary_page,
        publish_together, short_offset, bool(result.get("ab_test_enabled", False)),
    )


class PipelineGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"小说推文视频生产台 v{VERSION}")
        self.root.geometry("1320x820")
        self.root.minsize(1050, 680)
        self._install_text_edit_shortcuts()
        self._selected_job = ""
        self._rendered_log_job = ""
        self._rendered_log_text = None
        self._search_refs: dict[str, str] = {}
        self._search_seq = 0
        self._search_result_queue: queue.Queue = queue.Queue()
        self._dependency_check_running = False
        self._script_upload_running = False
        self._script_publish_paused = False
        self._youtube_schedule_submission_running = False
        self._youtube_schedule_submission_entry_id = ""
        self._youtube_schedule_queue_recovered = False
        self._active_browser_upload_jobs: dict[str, browser_upload._Job] = {}
        self._upload_stop_generation = 0
        self._image_failure_prompted: set[str] = set()
        # The task view is polled while a pipeline runs.  Keep a lightweight
        # filesystem fingerprint so an idle poll does not repeatedly parse
        # hundreds of status files and rebuild every Treeview row on Tk's UI
        # thread.  That made ordinary button clicks feel delayed in large job
        # libraries.
        self._job_table_refresh_key = None
        self._next_category_table_refresh_at = 0.0
        self._next_image_failure_scan_at = 0.0
        self._next_worker_recovery_at = 0.0
        self._pronunciation_resolution_cache: dict[str, dict[str, str]] = {}
        self._edge_available_voices: set[str] | None = None
        self._edge_voice_probe_running = False
        self._edge_voice_probe_error = ""
        self._last_valid_edge_voice = ""
        self._build_style()
        self._build_ui()
        self._poll_jobs()
        self._poll_log()
        self.root.after(350, self._emit_dependency_startup_logs)
        self.root.after(1600, self._maybe_start_dependency_check)
        self.root.after(700, self._maybe_start_hardware_autotune)
        self.root.after(900, self._start_edge_voice_detection)
        self.root.after(2400, self._maybe_check_update_on_startup)
        self.root.after(3500, self._poll_script_publish_queue)
        self.root.after(3600, self._poll_youtube_schedule_queue)

    def _install_text_edit_shortcuts(self):
        """Make Select All reliable in editable fields on every supported Tk build."""
        def select_all(event):
            widget = event.widget
            if isinstance(widget, tk.Text):
                if str(widget.cget("state")) != str(tk.NORMAL):
                    return None
                widget.tag_add(tk.SEL, "1.0", "end-1c")
                widget.mark_set(tk.INSERT, "end-1c")
                widget.see(tk.INSERT)
                return "break"

            if isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox)):
                if str(widget.cget("state")) in {str(tk.DISABLED), "readonly"}:
                    return None
                widget.selection_range(0, tk.END)
                widget.icursor(tk.END)
                return "break"
            return None

        # Some macOS Tk releases do not consistently map Command-A to the
        # SelectAll virtual event for Text widgets created inside scroll panes.
        # Bind the platform-native shortcut explicitly; other platforms retain
        # their conventional Control-A behaviour.
        modifier = "Command" if sys.platform == "darwin" else "Control"
        self.root.bind_all(f"<{modifier}-a>", select_all, add="+")
        self.root.bind_all(f"<{modifier}-A>", select_all, add="+")

    def _build_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(".", font=(UI_FONT, UI_FONT_SIZE))
        style.configure("Treeview", rowheight=34, font=(UI_FONT, UI_FONT_SIZE))
        style.configure("Treeview.Heading", font=(UI_FONT, UI_FONT_SIZE, "bold"))
        style.configure("Primary.TButton", font=(UI_FONT, UI_FONT_SIZE, "bold"))

    def _build_ui(self):
        outer = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        outer.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        left = ttk.Frame(outer)
        right = ttk.Frame(outer)
        outer.add(left, weight=3)
        outer.add(right, weight=2)

        left_pane = ttk.PanedWindow(left, orient=tk.VERTICAL)
        self._left_pane = left_pane
        left_pane.pack(fill=tk.BOTH, expand=True)
        source_area = ttk.Frame(left_pane)
        queue_area = ttk.Frame(left_pane)
        left_pane.add(source_area, weight=1)
        left_pane.add(queue_area, weight=1)

        self._build_source_panel(source_area)
        self._build_queue_panel(queue_area)
        self._build_right_panel(right)

        def set_default_left_split():
            left_pane.update_idletasks()
            height = left_pane.winfo_height()
            if height > 100:
                left_pane.sashpos(0, height // 2)

        self.root.after_idle(set_default_left_split)

    def _build_source_panel(self, parent):
        notebook = ttk.Notebook(parent)
        self._source_notebook = notebook
        notebook.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        library_tab = ttk.Frame(notebook, padding=8)
        file_tab = ttk.Frame(notebook, padding=8)
        project_tab = ttk.Frame(notebook, padding=8)
        category_tab = ttk.Frame(notebook, padding=8)
        notebook.add(library_tab, text="书库导入")
        notebook.add(file_tab, text="文件导入")
        notebook.add(project_tab, text="小说项目")
        notebook.add(category_tab, text="任务分类")
        self._source_library_tab = library_tab
        self._source_file_tab = file_tab
        self._source_project_tab = project_tab
        self._source_category_tab = category_tab
        self._task_category_active = False
        self._project_tab_active = False
        self._task_category_paths: dict[str, str] = {}
        self._project_tree_ids: dict[str, str] = {}

        search_row = ttk.Frame(library_tab)
        search_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(search_row, text="来源").pack(side=tk.LEFT)
        self.source_mode_var = tk.StringVar(value="fanqie")
        ttk.Radiobutton(search_row, text="番茄小说", variable=self.source_mode_var, value="fanqie").pack(side=tk.LEFT, padx=(6, 0))
        ttk.Radiobutton(search_row, text="日本文库", variable=self.source_mode_var, value="japanese").pack(side=tk.LEFT, padx=(4, 8))
        ttk.Label(search_row, text="小说名").pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        search_entry = ttk.Entry(search_row, textvariable=self.search_var, width=28)
        search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        search_entry.bind("<Return>", lambda _event: self._search_books())
        self.search_button = ttk.Button(search_row, text="搜索", command=self._search_books)
        self.search_button.pack(side=tk.LEFT)

        result_cols = ("title", "author", "source", "type", "paid", "latest", "ref")
        result_box = ttk.Frame(library_tab)
        result_box.pack(fill=tk.BOTH, expand=True)
        result_box.columnconfigure(0, weight=1)
        result_box.rowconfigure(0, weight=1)
        result_vscroll = ttk.Scrollbar(result_box, orient=tk.VERTICAL)
        result_hscroll = ttk.Scrollbar(result_box, orient=tk.HORIZONTAL)
        self.search_tree = ttk.Treeview(
            result_box,
            columns=result_cols,
            show="headings",
            height=6,
            selectmode="extended",
            xscrollcommand=result_hscroll.set,
            yscrollcommand=result_vscroll.set,
        )
        result_vscroll.configure(command=self.search_tree.yview)
        result_hscroll.configure(command=self.search_tree.xview)
        for col, text, width in [
            ("title", "书名", 180),
            ("author", "作者", 90),
            ("source", "来源", 70),
            ("type", "类型", 150),
            ("paid", "付费", 90),
            ("latest", "最新章节", 180),
            ("ref", "引用", 260),
        ]:
            self.search_tree.heading(col, text=text)
            self.search_tree.column(col, width=width, anchor=tk.W)
        self.search_tree.grid(row=0, column=0, sticky="nsew")
        result_vscroll.grid(row=0, column=1, sticky="ns")
        result_hscroll.grid(row=1, column=0, sticky="ew")

        library_actions = ttk.Frame(library_tab)
        library_actions.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(
            library_actions,
            text="可按住 Command 多选搜索结果",
            foreground="#666",
        ).pack(side=tk.LEFT)
        ttk.Button(
            library_actions,
            text="加入选中书籍",
            command=self._add_selected_search,
            style="Primary.TButton",
        ).pack(side=tk.RIGHT)
        ttk.Button(
            library_actions,
            text="加入长篇项目…",
            command=self._add_selected_search_to_longform,
        ).pack(side=tk.RIGHT, padx=(0, 6))

        import_row = ttk.Frame(file_tab)
        import_row.pack(fill=tk.X)
        import_button = ttk.Button(
            import_row,
            text="导入文件…",
            style="Primary.TButton",
            command=self._import_files_or_folders,
        )
        import_button.pack(side=tk.LEFT)
        ttk.Button(
            import_row,
            text="导入文件夹…",
            command=self._import_folder,
        ).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(
            import_row,
            text="TXT 加入长篇项目…",
            command=self._add_txt_to_longform,
        ).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Label(
            import_row,
            text="自动识别正文 TXT、同名 MP3 和同名读音词典",
            foreground="#666",
        ).pack(side=tk.LEFT, padx=(10, 0))

        self.pronunciation_dictionary_var = tk.StringVar()
        dictionary_status = ttk.Frame(file_tab)
        dictionary_status.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(dictionary_status, text="当前读音词典").pack(side=tk.LEFT)
        ttk.Entry(
            dictionary_status,
            textvariable=self.pronunciation_dictionary_var,
            state="readonly",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))

        ttk.Separator(file_tab, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)
        manual_row = ttk.Frame(file_tab)
        manual_row.pack(fill=tk.X)
        ttk.Label(manual_row, text="标题").pack(side=tk.LEFT)
        self.manual_title = tk.StringVar()
        ttk.Entry(manual_row, textvariable=self.manual_title, width=28).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        ttk.Button(
            manual_row,
            text="加入粘贴文本",
            command=self._add_manual_text,
        ).pack(side=tk.LEFT)

        ttk.Label(file_tab, text="粘贴正文").pack(anchor=tk.W, pady=(6, 0))
        self.manual_text = scrolledtext.ScrolledText(file_tab, height=4, wrap=tk.WORD, font=(UI_FONT, UI_FONT_SIZE))
        self.manual_text.pack(fill=tk.X, pady=(2, 0))

        project_scroll_host = ttk.Frame(project_tab)
        project_scroll_host.pack(fill=tk.BOTH, expand=True)
        project_canvas = tk.Canvas(project_scroll_host, highlightthickness=0, borderwidth=0)
        project_scrollbar = ttk.Scrollbar(
            project_scroll_host,
            orient=tk.VERTICAL,
            command=project_canvas.yview,
        )
        project_body = ttk.Frame(project_canvas, padding=8)
        project_body_window = project_canvas.create_window(
            (0, 0),
            window=project_body,
            anchor="nw",
        )

        def refresh_project_scrollregion(_event=None):
            project_canvas.configure(scrollregion=project_canvas.bbox("all"))

        def resize_project_body(event):
            project_canvas.itemconfigure(project_body_window, width=event.width)
            project_canvas.after_idle(refresh_project_scrollregion)

        project_body.bind("<Configure>", refresh_project_scrollregion)
        project_canvas.bind("<Configure>", resize_project_body)
        project_canvas.configure(yscrollcommand=project_scrollbar.set)
        project_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        project_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._project_canvas = project_canvas
        self._project_scrollbar = project_scrollbar

        ttk.Label(
            project_body,
            text="系列视频设置",
            font=(UI_FONT, UI_HEADING_FONT_SIZE + 2, "bold"),
        ).pack(anchor=tk.W, pady=(0, 6))

        project_actions = ttk.Frame(project_body)
        project_actions.pack(fill=tk.X)
        ttk.Button(
            project_actions,
            text="新建系列项目",
            style="Primary.TButton",
            command=self._create_series_project_before_import,
        ).pack(side=tk.LEFT)
        ttk.Button(
            project_actions,
            text="刷新项目",
            command=self._rebuild_project_tree,
        ).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(
            project_actions,
            text="将选中任务加入项目…",
            command=self._assign_selected_jobs_to_project_dialog,
        ).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(
            project_actions,
            text="将选中任务移出项目",
            command=self._remove_selected_jobs_from_project,
        ).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(
            project_actions,
            text="打开项目文件夹",
            command=self._open_selected_project_dir,
        ).pack(side=tk.LEFT, padx=(6, 0))
        project_manage_actions = ttk.Frame(project_body)
        project_manage_actions.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(
            project_manage_actions,
            text="项目详情/改名",
            command=self._show_project_details,
        ).pack(side=tk.LEFT)
        ttk.Button(
            project_manage_actions,
            text="人物档案",
            command=self._show_project_characters,
        ).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(
            project_manage_actions,
            text="删除项目",
            command=self._archive_selected_project,
        ).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(
            project_manage_actions,
            text="迁移旧系列",
            command=self._migrate_legacy_projects,
        ).pack(side=tk.RIGHT)

        self._project_series_section = CollapsibleSection(
            project_body,
            title="当前项目的统一名称与分集规则",
            expanded=True,
            on_layout_changed=refresh_project_scrollregion,
        )
        self._project_series_section.pack(fill=tk.X, pady=(8, 0))
        series_settings = self._project_series_section.content
        series_settings.columnconfigure(1, weight=1)
        self.project_shared_novel_title_var = tk.StringVar()
        self.project_shared_title_locked_var = tk.BooleanVar(value=True)
        self.project_ai_episode_title_var = tk.BooleanVar(value=True)
        self.project_ai_cover_copy_var = tk.BooleanVar(value=True)
        self.project_episode_start_var = tk.StringVar(value="1")
        self.project_episode_label_style_var = tk.StringVar(value="第{episode}集")
        self.project_upload_title_template_var = tk.StringVar(
            value="{series_title}｜{episode_label}｜{ai_title}"
        )
        self.project_cover_label_template_var = tk.StringVar(
            value="{series_title}【{episode_label}】"
        )
        ttk.Label(series_settings, text="统一小说名").grid(row=0, column=0, sticky="w")
        ttk.Entry(
            series_settings,
            textvariable=self.project_shared_novel_title_var,
        ).grid(row=0, column=1, sticky="ew", padx=(6, 8))
        ttk.Checkbutton(
            series_settings,
            text="锁定，禁止 AI 改名",
            variable=self.project_shared_title_locked_var,
        ).grid(row=0, column=2, sticky="w")
        toggle_row = ttk.Frame(series_settings)
        toggle_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        ttk.Checkbutton(
            toggle_row,
            text="允许 AI 生成每集标题",
            variable=self.project_ai_episode_title_var,
        ).pack(side=tk.LEFT)
        ttk.Checkbutton(
            toggle_row,
            text="允许 AI 生成封面文案",
            variable=self.project_ai_cover_copy_var,
        ).pack(side=tk.LEFT, padx=(12, 0))
        ttk.Label(toggle_row, text="集数起点").pack(side=tk.LEFT, padx=(16, 4))
        ttk.Entry(
            toggle_row,
            textvariable=self.project_episode_start_var,
            width=5,
        ).pack(side=tk.LEFT)
        ttk.Label(toggle_row, text="集数格式").pack(side=tk.LEFT, padx=(10, 4))
        ttk.Combobox(
            toggle_row,
            textvariable=self.project_episode_label_style_var,
            values=["第{episode}集", "第{episode}話", "{episode:02d}", "第{episode}部"],
            width=14,
        ).pack(side=tk.LEFT)
        ttk.Label(series_settings, text="上传标题格式").grid(row=2, column=0, sticky="w", pady=(5, 0))
        ttk.Entry(
            series_settings,
            textvariable=self.project_upload_title_template_var,
        ).grid(row=2, column=1, columnspan=2, sticky="ew", padx=(6, 0), pady=(5, 0))
        ttk.Label(series_settings, text="封面系列标记").grid(row=3, column=0, sticky="w", pady=(5, 0))
        ttk.Entry(
            series_settings,
            textvariable=self.project_cover_label_template_var,
        ).grid(row=3, column=1, sticky="ew", padx=(6, 8), pady=(5, 0))
        series_setting_actions = ttk.Frame(series_settings)
        series_setting_actions.grid(row=3, column=2, sticky="e", pady=(5, 0))
        ttk.Button(
            series_setting_actions,
            text="保存系列设置",
            command=self._save_current_project_series_settings,
        ).pack(side=tk.LEFT)
        ttk.Button(
            series_setting_actions,
            text="导入正文到此项目…",
            style="Primary.TButton",
            command=self._import_into_current_project,
        ).pack(side=tk.LEFT, padx=(6, 0))

        self._project_longform_section = CollapsibleSection(
            project_body,
            title="长篇连续制作（手动开启，书库和 TXT 通用）",
            expanded=False,
            on_layout_changed=refresh_project_scrollregion,
        )
        self._project_longform_section.pack(fill=tk.X, pady=(8, 0))
        longform_settings = self._project_longform_section.content
        self.project_longform_enabled_var = tk.BooleanVar(value=False)
        self.project_longform_min_final_chars_var = tk.StringVar(value=str(config.get("longform_default_min_final_chars", 18000)))
        self.project_longform_target_final_chars_var = tk.StringVar(value=str(config.get("longform_default_target_final_chars", 22000)))
        self.project_longform_max_final_chars_var = tk.StringVar(value=str(config.get("longform_default_max_final_chars", 88000)))
        self.project_longform_batch_count_var = tk.StringVar(value=str(config.get("longform_default_batch_episode_count", 5)))
        self.project_longform_name_memory_var = tk.BooleanVar(value=False)
        self.project_longform_character_lock_var = tk.BooleanVar(value=False)
        self.project_longform_rewrite_categories_var = tk.StringVar(value="人名")
        longform_row = ttk.Frame(longform_settings)
        longform_row.pack(fill=tk.X)
        ttk.Checkbutton(longform_row, text="启用按字数连续分集", variable=self.project_longform_enabled_var).pack(side=tk.LEFT)
        ttk.Label(longform_row, text="洗稿后最少字数").pack(side=tk.LEFT, padx=(16, 4))
        ttk.Entry(longform_row, textvariable=self.project_longform_min_final_chars_var, width=8).pack(side=tk.LEFT)
        ttk.Label(longform_row, text="目标字数").pack(side=tk.LEFT, padx=(10, 4))
        ttk.Entry(longform_row, textvariable=self.project_longform_target_final_chars_var, width=8).pack(side=tk.LEFT)
        ttk.Label(longform_row, text="最多字数").pack(side=tk.LEFT, padx=(10, 4))
        ttk.Entry(longform_row, textvariable=self.project_longform_max_final_chars_var, width=8).pack(side=tk.LEFT)
        ttk.Label(longform_row, text="本轮集数").pack(side=tk.LEFT, padx=(10, 4))
        ttk.Entry(longform_row, textvariable=self.project_longform_batch_count_var, width=5).pack(side=tk.LEFT)
        longform_flags = ttk.Frame(longform_settings)
        longform_flags.pack(fill=tk.X, pady=(5, 0))
        ttk.Checkbutton(longform_flags, text="项目级专名记忆（洗稿后跨集一致）", variable=self.project_longform_name_memory_var).pack(side=tk.LEFT)
        ttk.Checkbutton(longform_flags, text="项目级人设与参考图锁定", variable=self.project_longform_character_lock_var).pack(side=tk.LEFT, padx=(16, 0))
        ttk.Label(longform_flags, text="替换类别").pack(side=tk.LEFT, padx=(16, 4))
        ttk.Entry(longform_flags, textvariable=self.project_longform_rewrite_categories_var, width=24).pack(side=tk.LEFT)
        ttk.Label(longform_settings, text="例如：人名、地名；仅替换填写的类别，城市名/地点按地名处理。", foreground="#666").pack(anchor=tk.W, pady=(5, 0))
        ttk.Label(longform_settings, text="优先接近目标字数；最少/最多字数仅兜底，不会拆分章节。", foreground="#666").pack(anchor=tk.W, pady=(5, 0))
        longform_actions = ttk.Frame(longform_settings)
        longform_actions.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(longform_actions, text="保存长篇设置", command=self._save_current_project_series_settings).pack(side=tk.LEFT)
        ttk.Button(longform_actions, text="创建本轮任务组", style="Primary.TButton", command=self._create_current_longform_batch).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(longform_actions, text="恢复已暂停任务组", command=self._resume_current_longform_batch).pack(side=tk.LEFT, padx=(6, 0))

        project_tree_box = ttk.Frame(project_body)
        project_tree_box.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
        project_tree_box.columnconfigure(0, weight=1)
        project_tree_box.rowconfigure(0, weight=1)
        project_scroll = ttk.Scrollbar(project_tree_box, orient=tk.VERTICAL)
        self.project_tree = ttk.Treeview(
            project_tree_box,
            columns=("count",),
            show="tree headings",
            height=6,
            selectmode="browse",
            yscrollcommand=project_scroll.set,
        )
        project_scroll.configure(command=self.project_tree.yview)
        self.project_tree.heading("#0", text="小说项目")
        self.project_tree.heading("count", text="任务数")
        self.project_tree.column("#0", width=360, minwidth=160, stretch=True)
        self.project_tree.column("count", width=70, minwidth=55, stretch=False, anchor=tk.CENTER)
        self.project_tree.grid(row=0, column=0, sticky="nsew")
        project_scroll.grid(row=0, column=1, sticky="ns")
        self.project_tree.bind("<<TreeviewSelect>>", self._on_project_selected)

        def pointer_inside(widget, event):
            x = event.x_root
            y = event.y_root
            left = widget.winfo_rootx()
            top = widget.winfo_rooty()
            return left <= x < left + widget.winfo_width() and top <= y < top + widget.winfo_height()

        def scroll_project(event, units=None):
            if pointer_inside(self.project_tree, event):
                return None
            if units is None:
                units = _mousewheel_units(int(getattr(event, "delta", 0) or 0), sys.platform)
            if not units:
                return None
            project_canvas.yview_scroll(units, "units")
            return "break"

        def scroll_project_under_pointer(event, units=None):
            if pointer_inside(project_canvas, event):
                return scroll_project(event, units)
            return None

        project_canvas.bind("<MouseWheel>", scroll_project, add="+")
        project_canvas.bind("<Button-4>", lambda event: scroll_project(event, -1), add="+")
        project_canvas.bind("<Button-5>", lambda event: scroll_project(event, 1), add="+")
        self.root.bind_all("<MouseWheel>", scroll_project_under_pointer, add="+")
        self.root.bind_all(
            "<Button-4>",
            lambda event: scroll_project_under_pointer(event, -1),
            add="+",
        )
        self.root.bind_all(
            "<Button-5>",
            lambda event: scroll_project_under_pointer(event, 1),
            add="+",
        )

        category_source_row = ttk.Frame(category_tab)
        category_source_row.pack(fill=tk.X)
        ttk.Label(category_source_row, text="文本来源目录").pack(side=tk.LEFT)
        self.task_category_root_var = tk.StringVar(value=str(config.get("task_category_root", "") or ""))
        ttk.Entry(
            category_source_row,
            textvariable=self.task_category_root_var,
            state="readonly",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        ttk.Button(
            category_source_row,
            text="选择目录…",
            command=self._choose_task_category_root,
        ).pack(side=tk.LEFT)
        ttk.Button(
            category_source_row,
            text="全部来源",
            command=self._clear_task_category_root,
        ).pack(side=tk.LEFT, padx=(6, 0))

        category_controls = ttk.Frame(category_tab)
        category_controls.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(category_controls, text="排序").pack(side=tk.LEFT)
        saved_category_sort = str(config.get("task_category_sort", "名称自然排序") or "名称自然排序")
        if saved_category_sort not in {"名称自然排序", "添加日期", "文本修改日期", "任务更新时间", "制作阶段"}:
            saved_category_sort = "名称自然排序"
        self.task_category_sort_var = tk.StringVar(value=saved_category_sort)
        sort_combo = ttk.Combobox(
            category_controls,
            textvariable=self.task_category_sort_var,
            values=["名称自然排序", "添加日期", "文本修改日期", "任务更新时间", "制作阶段"],
            state="readonly",
            width=14,
        )
        sort_combo.pack(side=tk.LEFT, padx=(6, 0))
        saved_category_direction = str(config.get("task_category_direction", "升序") or "升序")
        if saved_category_direction not in {"升序", "降序"}:
            saved_category_direction = "升序"
        self.task_category_direction_var = tk.StringVar(value=saved_category_direction)
        direction_combo = ttk.Combobox(
            category_controls,
            textvariable=self.task_category_direction_var,
            values=["升序", "降序"],
            state="readonly",
            width=7,
        )
        direction_combo.pack(side=tk.LEFT, padx=6)
        ttk.Button(
            category_controls,
            text="选择当前显示的全部任务",
            command=self._select_all_visible_jobs,
        ).pack(side=tk.RIGHT)
        sort_combo.bind("<<ComboboxSelected>>", self._on_task_category_sort_changed)
        direction_combo.bind("<<ComboboxSelected>>", self._on_task_category_sort_changed)

        category_tree_box = ttk.Frame(category_tab)
        category_tree_box.pack(fill=tk.BOTH, expand=True, pady=(6, 0))
        category_tree_box.columnconfigure(0, weight=1)
        category_tree_box.rowconfigure(0, weight=1)
        category_scroll = ttk.Scrollbar(category_tree_box, orient=tk.VERTICAL)
        self.task_category_tree = ttk.Treeview(
            category_tree_box,
            columns=("count",),
            show="tree headings",
            height=6,
            selectmode="browse",
            yscrollcommand=category_scroll.set,
        )
        category_scroll.configure(command=self.task_category_tree.yview)
        self.task_category_tree.heading("#0", text="来源目录分类")
        self.task_category_tree.heading("count", text="任务数")
        self.task_category_tree.column("#0", width=340, minwidth=120, stretch=True)
        self.task_category_tree.column("count", width=70, minwidth=55, stretch=False, anchor=tk.CENTER)
        self.task_category_tree.grid(row=0, column=0, sticky="nsew")
        category_scroll.grid(row=0, column=1, sticky="ns")
        self.task_category_tree.bind("<<TreeviewSelect>>", self._on_task_category_selected)

        def resize_source_notebook(_event=None):
            selected = notebook.select()
            if not selected:
                return
            left_pane = getattr(self, "_left_pane", None)
            previous_sash = None
            if left_pane is not None and left_pane.winfo_height() > 100:
                try:
                    previous_sash = left_pane.sashpos(0)
                except tk.TclError:
                    pass
            page = notebook.nametowidget(selected)
            page.update_idletasks()
            if page is project_tab:
                available_height = parent.winfo_height()
                if available_height > 1:
                    notebook.configure(height=max(1, available_height - 8))
                project_canvas.after_idle(refresh_project_scrollregion)
            else:
                notebook.configure(height=page.winfo_reqheight())
            if previous_sash is not None:
                self.root.after_idle(lambda: left_pane.sashpos(0, previous_sash))
            category_active = page is category_tab
            project_active = page is project_tab
            if category_active != self._task_category_active:
                self._task_category_active = category_active
                if hasattr(self, "job_tree"):
                    self.job_tree.selection_remove(self.job_tree.selection())
                    self._selected_job = ""
                    if category_active:
                        self._rebuild_task_category_tree()
                    self._refresh_jobs(force=True)
            if project_active != self._project_tab_active:
                self._project_tab_active = project_active
                if hasattr(self, "job_tree"):
                    self.job_tree.selection_remove(self.job_tree.selection())
                    self._selected_job = ""
                    if project_active:
                        self._rebuild_project_tree()
                    self._refresh_jobs()

        notebook.bind("<<NotebookTabChanged>>", resize_source_notebook)
        self.root.after_idle(resize_source_notebook)

    def _build_queue_panel(self, parent):
        box = ttk.LabelFrame(parent, text="任务队列", padding=8)
        box.pack(fill=tk.BOTH, expand=True)

        queue_pane = ttk.PanedWindow(box, orient=tk.VERTICAL)
        queue_pane.pack(fill=tk.BOTH, expand=True)

        toolbar_box = ttk.Frame(queue_pane, padding=4)
        self.job_selection_count_var = tk.StringVar(value="已选中 0 个任务")
        ttk.Label(
            toolbar_box,
            textvariable=self.job_selection_count_var,
            font=(UI_FONT, UI_SMALL_FONT_SIZE, "bold"),
            foreground="#1f5f91",
        ).pack(anchor=tk.W, padx=4, pady=(0, 3))
        action_bar = ttk.Frame(toolbar_box)
        action_bar.pack(fill=tk.X)
        ttk.Button(action_bar, text="启动", command=self._start_jobs, style="Primary.TButton").pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            action_bar,
            text="预备分模式",
            command=self._prepare_selected_jobs_for_preliminary_scoring,
        ).pack(side=tk.LEFT)
        ttk.Button(action_bar, text="停止", command=self._stop_jobs).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(action_bar, text="停止上传", command=self._stop_all_uploads).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(action_bar, text="取消预约", command=self._cancel_selected_youtube_schedules).pack(side=tk.LEFT, padx=(6, 0))

        cols = (
            "job_id", "stage", "short", "progress", "worker", "audio", "dictionary",
            "title", "video", "scheduled_at", "channel", "uploaded_at", "youtube",
        )
        tree_box = ttk.Frame(queue_pane)
        queue_pane.add(toolbar_box, weight=0)
        queue_pane.add(tree_box, weight=1)
        tree_box.columnconfigure(0, weight=1)
        tree_box.rowconfigure(0, weight=1)
        tree_vscroll = ttk.Scrollbar(tree_box, orient=tk.VERTICAL)
        tree_hscroll = ttk.Scrollbar(tree_box, orient=tk.HORIZONTAL)
        self.job_tree = ttk.Treeview(
            tree_box,
            columns=cols,
            show="headings",
            selectmode="extended",
            xscrollcommand=tree_hscroll.set,
            yscrollcommand=tree_vscroll.set,
        )
        tree_vscroll.configure(command=self.job_tree.yview)
        tree_hscroll.configure(command=self.job_tree.xview)
        headings = {
            "job_id": "任务ID",
            "stage": "制作阶段",
            "short": "Short",
            "progress": "进度",
            "worker": "Worker",
            "audio": "音频来源",
            "dictionary": "读音词典",
            "title": "标题",
            "video": "视频",
            "scheduled_at": "预约时间",
            "channel": "上传频道",
            "uploaded_at": "上传时间",
            "youtube": "YouTube",
        }
        widths = {
            "job_id": 95,
            "stage": 88,
            "short": 68,
            "progress": 56,
            "worker": 72,
            "audio": 74,
            "dictionary": 82,
            "title": 130,
            "video": 140,
            "scheduled_at": 92,
            "channel": 110,
            "uploaded_at": 112,
            "youtube": 140,
        }
        min_widths = {
            "job_id": 58,
            "stage": 52,
            "short": 52,
            "progress": 44,
            "worker": 50,
            "audio": 52,
            "dictionary": 58,
            "title": 60,
            "video": 60,
            "scheduled_at": 72,
            "channel": 72,
            "uploaded_at": 82,
            "youtube": 60,
        }
        saved_widths = config.get("job_table_column_widths", {})
        if not isinstance(saved_widths, dict):
            saved_widths = {}
        for col in cols:
            # Ignore invalid old values, and keep Tk's minimum width contract.
            try:
                saved_width = int(saved_widths.get(col, widths[col]))
            except (TypeError, ValueError):
                saved_width = widths[col]
            width = max(min_widths[col], saved_width)
            self.job_tree.heading(col, text=headings[col])
            self.job_tree.column(
                col,
                width=width,
                minwidth=min_widths[col],
                stretch=False,
                anchor=tk.W,
            )
        self._job_table_columns = cols
        self._job_table_headings = headings
        self._apply_job_table_columns()
        self.job_tree.grid(row=0, column=0, sticky="nsew")
        tree_vscroll.grid(row=0, column=1, sticky="ns")
        tree_hscroll.grid(row=1, column=0, sticky="ew")
        self.job_tree.bind("<<TreeviewSelect>>", self._on_job_select)
        self.job_tree.bind("<Button-3>", self._show_job_context_menu)
        self.job_tree.bind("<Button-2>", self._show_job_context_menu)
        self.job_tree.bind("<Control-Button-1>", self._show_job_context_menu)
        self._job_tree_column_resize_started = False
        self.job_tree.bind("<ButtonPress-1>", self._remember_job_column_resize_start, add="+")
        self.job_tree.bind(
            "<ButtonRelease-1>",
            self._finish_job_column_resize,
            add="+",
        )
        self.job_context_menu = tk.Menu(self.root, tearoff=False)
        for label, command in (
            ("启动", self._start_selected),
            ("继续", self._continue_selected),
            ("加入排队序列", self._enqueue_selected_jobs),
            ("预备分模式", self._prepare_selected_jobs_for_preliminary_scoring),
        ):
            self.job_context_menu.add_command(label=label, command=command)
        self.job_context_menu.add_command(
            label="将 YouTube 状态改为上传成功",
            command=self._mark_selected_jobs_youtube_uploaded,
            state=tk.DISABLED,
        )
        self._youtube_mark_uploaded_menu_index = self.job_context_menu.index(tk.END)
        self.job_schedule_menu = tk.Menu(self.job_context_menu, tearoff=False)
        self.job_schedule_menu.add_command(label="1.油管内定时", command=self._schedule_selected_jobs_on_youtube)
        self.job_schedule_menu.add_command(
            label="2.处理油管内定时待检查项",
            command=self._resolve_selected_youtube_schedule_review,
        )
        self.job_schedule_menu.add_command(label="3.脚本内定时", command=self._schedule_selected_jobs_in_script)
        self.job_context_menu.add_cascade(label="定时任务", menu=self.job_schedule_menu)
        # A cascade opens to the right on hover, keeping the everyday actions
        # compact while grouping every recovery/retry path in one Adobe-like menu.
        self.job_retry_menu = tk.Menu(self.job_context_menu, tearoff=False)
        for label, command in (
            ("全部重试（重新生图）", self._retry_all),
            ("重新生成标题概梗", self._regenerate_selected_marketing),
            ("重做 TTS", self._redo_tts),
            ("指定段配音修复", self._retry_tts_segments),
            ("重试（生图除外）", self._retry_from_clean_reuse_images),
            ("仅重试合成", self._compose_selected),
            ("重试 Short", self._regenerate_selected_shorts),
        ):
            self.job_retry_menu.add_command(label=label, command=command)
        self.job_context_menu.add_cascade(label="重试", menu=self.job_retry_menu)
        self.job_context_menu.add_separator()
        self.job_context_menu.add_command(
            label="加入小说项目…",
            command=self._assign_selected_jobs_to_project_dialog,
        )
        self.job_context_menu.add_command(
            label="移出小说项目",
            command=self._remove_selected_jobs_from_project,
        )
        self.job_context_menu.add_command(label="打开任务文件夹", command=self._open_selected_output_dir)
        self.job_context_menu.add_command(label="删除选中任务", command=self._delete_selected_jobs)
        self.job_context_menu.add_separator()
        self.job_context_menu.add_command(label="刷新", command=self._refresh_jobs)
        self._job_tree_hscroll = tree_hscroll
        self._job_tree_vscroll = tree_vscroll

    def _build_right_panel(self, parent):
        notebook = ttk.Notebook(parent)
        self._right_notebook = notebook
        notebook.pack(fill=tk.BOTH, expand=True)

        log_tab = ttk.Frame(notebook, padding=6)
        cfg_tab = ttk.Frame(notebook, padding=8)
        notebook.add(log_tab, text="实时日志")
        notebook.add(cfg_tab, text="流水线配置")
        try:
            from app.update_tab import UpdateTab

            self.update_tab = UpdateTab(notebook, config)
            notebook.add(self.update_tab.frame, text="软件更新")
        except Exception as exc:
            self.update_tab = None
            self._append_probe_log(f"[软件更新] 更新页加载失败：{exc}")

        log_actions = ttk.Frame(log_tab)
        log_actions.pack(fill=tk.X, pady=(0, 5))
        ttk.Button(log_actions, text="复制全部日志", command=self._copy_all_log).pack(side=tk.RIGHT)
        self.log_text = scrolledtext.ScrolledText(log_tab, wrap=tk.WORD, font=(MONO_FONT, UI_SMALL_FONT_SIZE))
        self.log_text.pack(fill=tk.BOTH, expand=True)

        self._build_config_panel(cfg_tab)

    def _build_config_panel(self, parent):
        self.vars: dict[str, tk.Variable] = {}
        self.combo_widgets: dict[str, ttk.Combobox] = {}
        self.entry_widgets: dict[str, ttk.Entry] = {}
        self._config_sections: dict[str, dict] = {}
        self._model_mirrors: dict[str, dict] = {}
        self._secret_widgets: dict[str, dict] = {}

        footer = ttk.Frame(parent)
        footer.pack(side=tk.BOTTOM, fill=tk.X, pady=(6, 0))
        ttk.Button(footer, text="保存到当前方案", style="Primary.TButton", command=self._save_profile).pack(side=tk.RIGHT)
        ttk.Button(footer, text="套用此方案到选中任务", command=self._apply_profile_to_selected_jobs).pack(side=tk.RIGHT, padx=(0, 6))

        scroll_area = ttk.Frame(parent)
        scroll_area.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(scroll_area, highlightthickness=0)
        scroll = ttk.Scrollbar(scroll_area, orient=tk.VERTICAL, command=canvas.yview)
        body = ttk.Frame(canvas)
        # The section heading that has just scrolled past the top is repeated
        # here.  Keeping this widget outside the canvas makes it genuinely
        # fixed while the settings body scrolls.
        sticky_header = ttk.Frame(scroll_area, relief=tk.RIDGE, borderwidth=1, padding=(9, 5))
        sticky_title = ttk.Label(
            sticky_header,
            font=(UI_FONT, UI_HEADING_FONT_SIZE, "bold"),
            cursor="hand2",
        )
        sticky_title.pack(side=tk.LEFT, fill=tk.X, expand=True)
        sticky_arrow = ttk.Label(sticky_header, width=3, anchor=tk.CENTER, cursor="hand2")
        sticky_arrow.pack(side=tk.RIGHT)
        sticky_state: dict[str, dict | None] = {"section": None}
        body.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        body_window = canvas.create_window((0, 0), window=body, anchor="nw")

        def update_sticky_header():
            """Show the current settings section title at the top while scrolling."""
            canvas.update_idletasks()
            viewport_top = canvas.canvasy(0)
            current = None
            for state in self._config_sections.values():
                header = state.get("header")
                container = state.get("container")
                header_y = (
                    container.winfo_y() + header.winfo_y()
                    if header is not None and container is not None
                    else None
                )
                if header_y is not None and header_y < viewport_top:
                    current = state
                else:
                    break
            if current is None:
                sticky_header.place_forget()
                sticky_state["section"] = None
                return
            sticky_state["section"] = current
            sticky_title.configure(
                text=f"方案：{config.get('active_profile', '配置1')}　{current['title']}"
            )
            sticky_arrow.configure(text="▼" if current["expanded"] else "▶")
            sticky_header.place(x=0, y=0, width=canvas.winfo_width())

        self._update_config_sticky_header = update_sticky_header

        def on_canvas_configure(event):
            canvas.itemconfigure(body_window, width=event.width)
            if sticky_state["section"] is not None:
                sticky_header.place_configure(width=event.width)
            canvas.after_idle(update_sticky_header)

        def on_canvas_scroll(first, last):
            scroll.set(first, last)
            canvas.after_idle(update_sticky_header)

        canvas.bind("<Configure>", on_canvas_configure)
        canvas.configure(yscrollcommand=on_canvas_scroll)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        def scroll_config(event, units: int | None = None):
            if units is None:
                delta = int(getattr(event, "delta", 0) or 0)
                if not delta:
                    return None
                units = -delta if sys.platform == "darwin" else -int(delta / 120)
                if units == 0:
                    units = -1 if delta > 0 else 1
            canvas.yview_scroll(units, "units")
            canvas.after_idle(update_sticky_header)
            return "break"

        section_parent = body

        def section(title: str, *, expanded: bool = False):
            nonlocal section_parent
            container = ttk.Frame(body)
            container.pack(fill=tk.X, pady=(0, 6))

            header = ttk.Frame(container, relief=tk.RIDGE, borderwidth=1, padding=(9, 5))
            header.pack(fill=tk.X)
            title_label = ttk.Label(
                header,
                text=title,
                font=(UI_FONT, UI_HEADING_FONT_SIZE, "bold"),
                cursor="hand2",
            )
            title_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
            arrow = ttk.Label(
                header,
                text="▼" if expanded else "▶",
                width=3,
                anchor=tk.CENTER,
                cursor="hand2",
            )
            arrow.pack(side=tk.RIGHT)

            content = ttk.Frame(container, padding=(8, 4, 4, 4))
            state = {
                "title": title,
                "expanded": expanded,
                "content": content,
                "arrow": arrow,
                "header": header,
                "container": container,
            }
            self._config_sections[title] = state

            def toggle(_event=None):
                state["expanded"] = not state["expanded"]
                if state["expanded"]:
                    content.pack(fill=tk.X)
                    arrow.configure(text="▼")
                else:
                    content.pack_forget()
                    arrow.configure(text="▶")
                if sticky_state["section"] is state:
                    sticky_arrow.configure(text="▼" if state["expanded"] else "▶")
                canvas.after_idle(lambda: canvas.configure(scrollregion=canvas.bbox("all")))
                canvas.after_idle(update_sticky_header)
                return "break"

            header.bind("<Button-1>", toggle)
            title_label.bind("<Button-1>", toggle)
            arrow.bind("<Button-1>", toggle)
            # The fixed copy uses exactly the same toggle handler as the
            # original header, so its behaviour stays consistent.
            def toggle_sticky(_event=None):
                current = sticky_state["section"]
                if current is None:
                    return "break"
                current["expanded"] = not current["expanded"]
                if current["expanded"]:
                    current["content"].pack(fill=tk.X)
                    current["arrow"].configure(text="▼")
                else:
                    current["content"].pack_forget()
                    current["arrow"].configure(text="▶")
                sticky_arrow.configure(text="▼" if current["expanded"] else "▶")
                canvas.after_idle(lambda: canvas.configure(scrollregion=canvas.bbox("all")))
                canvas.after_idle(update_sticky_header)
                return "break"

            sticky_header.bind("<Button-1>", toggle_sticky)
            sticky_title.bind("<Button-1>", toggle_sticky)
            sticky_arrow.bind("<Button-1>", toggle_sticky)
            if expanded:
                content.pack(fill=tk.X)
            section_parent = content
            return content

        def row(label: str, key: str, default="", width=30, parent=None):
            line = ttk.Frame(parent or section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = tk.StringVar(value=str(config.get(key, default)))
            widget = ttk.Entry(line, textvariable=var, width=width)
            widget.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self.vars[key] = var
            self.entry_widgets[key] = widget
            return var

        def secret_row(label: str, key: str, default="", parent=None):
            line = ttk.Frame(parent or section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = tk.StringVar(value=str(config.get(key, default)))
            entry = ttk.Entry(line, textvariable=var, show="●")
            entry.pack(side=tk.LEFT, fill=tk.X, expand=True)

            def toggle_visibility():
                hidden = bool(entry.cget("show"))
                entry.configure(show="" if hidden else "●")
                eye_button.configure(text="🙈" if hidden else "👁")

            def restore_copy_button():
                try:
                    copy_button.configure(text="复制")
                except tk.TclError:
                    pass

            def copy_secret():
                value = clean_api_key(var.get())
                if not value:
                    copy_button.configure(text="无内容")
                    copy_button.after(1200, restore_copy_button)
                    return
                self.root.clipboard_clear()
                self.root.clipboard_append(value)
                copy_button.configure(text="已复制")
                copy_button.after(1200, restore_copy_button)

            eye_button = ttk.Button(line, text="👁", width=3, command=toggle_visibility)
            eye_button.pack(side=tk.LEFT, padx=(5, 0))
            copy_button = ttk.Button(line, text="复制", width=5, command=copy_secret)
            copy_button.pack(side=tk.LEFT, padx=(5, 0))
            self.vars[key] = var
            self._secret_widgets[key] = {
                "var": var,
                "entry": entry,
                "eye_button": eye_button,
                "copy_button": copy_button,
            }
            return var

        def textrow(label: str, key: str, default="", height=3):
            line = ttk.Frame(section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT, anchor=tk.N)
            widget = tk.Text(line, height=height, wrap=tk.WORD, font=(UI_FONT, UI_SMALL_FONT_SIZE))
            widget.insert("1.0", str(config.get(key, default)))
            widget.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self.vars[key] = _TextValue(widget)
            return widget

        def combo(label: str, key: str, values: list[str], default="", parent=None):
            line = ttk.Frame(parent or section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = tk.StringVar(value=str(config.get(key, default or (values[0] if values else ""))))
            widget = ttk.Combobox(line, textvariable=var, values=values, state="readonly")
            widget.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self.vars[key] = var
            self.combo_widgets[key] = widget

        def relay_station_combo(label: str, key: str, parent=None):
            """A compact selector backed by the shared API-account library."""
            try:
                station_count = max(1, min(6, int(config.get("relay_station_count", 1) or 1)))
            except (TypeError, ValueError):
                station_count = 1
            choices = self._relay_account_choices(station_count)
            try:
                selected = int(config.get(key, 0) or 0)
            except (TypeError, ValueError):
                selected = 0
            line = ttk.Frame(parent or section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = tk.StringVar(value=choices[selected] if 0 <= selected < len(choices) else choices[0])
            widget = ttk.Combobox(line, textvariable=var, values=choices, state="readonly")
            widget.pack(side=tk.LEFT, fill=tk.X, expand=True)

            def store_selection(*_args):
                value = var.get()
                match = re.match(r"账户\s+(\d+)", value)
                number = int(match.group(1)) if match else 0
                self.vars[key].set(str(number))

            # Keep a numeric hidden value so the normal form-save path and
            # runtime config retain a simple stable schema.
            self.vars[key] = tk.StringVar(value=str(selected))
            var.trace_add("write", store_selection)
            self.combo_widgets[key] = widget

        def model_combo(label: str, key: str, default="", values: list[str] | None = None, parent=None):
            line = ttk.Frame(parent or section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = tk.StringVar(value=str(config.get(key, default)))
            widget = ttk.Combobox(line, textvariable=var, values=values or [], state="normal")
            widget.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self.vars[key] = var
            self.combo_widgets[key] = widget
            return var

        def api_model_combo(
            label: str,
            key: str,
            section_title: str,
            default="",
            values: list[str] | None = None,
            parent=None,
        ):
            var = model_combo(label, key, default, values, parent=parent)
            self._model_mirrors[key] = {
                "api_var": var,
                "section_var": None,
                "section_title": section_title,
                "label": label,
            }
            return var

        def section_model_combo(label: str, key: str, default="", values: list[str] | None = None):
            line = ttk.Frame(section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = tk.StringVar(value=str(config.get(key, default)))
            widget = ttk.Combobox(line, textvariable=var, values=values or [], state="normal")
            widget.pack(side=tk.LEFT, fill=tk.X, expand=True)
            mirror = self._model_mirrors.get(key)
            if mirror is None:
                raise KeyError(f"API model field must be created before section mirror: {key}")
            mirror["section_var"] = var
            mirror["section_widget"] = widget
            return var

        def check(label: str, key: str):
            line = ttk.Frame(section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = tk.StringVar(value="开启" if bool(config.get(key, False)) else "关闭")
            ttk.Combobox(line, textvariable=var, values=["开启", "关闭"], state="readonly", width=12).pack(side=tk.LEFT)
            self.vars[key] = var

        def synced_check(label: str, key: str):
            """Render the same setting in multiple sections with one shared value."""
            line = ttk.Frame(section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = self.vars.get(key)
            if var is None:
                var = tk.StringVar(value="开启" if bool(config.get(key, False)) else "关闭")
                self.vars[key] = var
            ttk.Combobox(
                line, textvariable=var, values=["开启", "关闭"], state="readonly", width=12
            ).pack(side=tk.LEFT)

        def synced_combo(label: str, key: str, values: list[str]):
            """Render a second selector backed by the exact same setting variable."""
            line = ttk.Frame(section_parent)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = self.vars.get(key)
            if var is None:
                raise KeyError(f"Shared selector must be created before its mirror: {key}")
            widget = ttk.Combobox(line, textvariable=var, values=values, state="readonly")
            widget.pack(side=tk.LEFT, fill=tk.X, expand=True)
            return widget

        def buttons(*items: tuple[str, callable]):
            line = ttk.Frame(section_parent)
            line.pack(fill=tk.X, pady=(5, 3))
            ttk.Label(line, text="", width=18).pack(side=tk.LEFT)
            for text, command in items:
                ttk.Button(line, text=text, command=command).pack(side=tk.LEFT, padx=(0, 6))

        def subheading(title: str, note: str = ""):
            line = ttk.Frame(section_parent)
            line.pack(fill=tk.X, pady=(10, 3))
            ttk.Label(line, text=title, font=(UI_FONT, UI_FONT_SIZE, "bold")).pack(anchor=tk.W)
            if note:
                ttk.Label(line, text=note, foreground="#666", wraplength=520).pack(anchor=tk.W, pady=(2, 0))
            ttk.Separator(section_parent).pack(fill=tk.X, pady=(0, 3))

        profile_box = ttk.LabelFrame(body, text="配置方案", padding=6)
        profile_box.pack(fill=tk.X, pady=(0, 8))
        profile_line = ttk.Frame(profile_box)
        profile_line.pack(fill=tk.X)
        ttk.Label(profile_line, text="当前方案", width=18).pack(side=tk.LEFT)
        self.profile_var = tk.StringVar(value=str(config.get("active_profile", "配置1")))
        self.profile_combo = ttk.Combobox(
            profile_line,
            textvariable=self.profile_var,
            values=config.list_profiles(),
            state="normal",
            width=20,
        )
        self.profile_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(profile_line, text="新增", width=6, command=self._create_profile).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(profile_line, text="删除", width=6, command=self._delete_profile).pack(side=tk.LEFT, padx=(6, 0))
        # Selecting a profile from the drop-down must load its saved values.
        # Without this binding, only the displayed name changes while all form
        # fields (and the configuration used for a run) remain from the prior profile.
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_selected)
        profile_menu = tk.Menu(profile_box, tearoff=False)
        profile_menu.add_command(label="导出完整个人配置…", command=self._export_personal_config)
        profile_menu.add_command(label="导入个人配置…", command=self._import_personal_config)
        self._profile_context_menu = profile_menu
        for widget in (profile_box, profile_line, self.profile_combo):
            widget.bind("<Button-3>", self._show_profile_context_menu, add="+")

        section("系统与依赖")
        check("启动时检测依赖", "dependency_check_on_startup")
        check("自动安装 Python 包", "dependency_auto_install_python")
        check("自动下载 FFmpeg", "dependency_auto_install_ffmpeg")
        check("自动安装 Chrome", "dependency_auto_install_browser")
        check("启动时检查更新", "update_check_on_startup")
        row("反馈入口 URL", "feedback_issue_url", "", width=48)
        row("PIP 镜像", "dependency_pip_index_url", "", width=48)
        row("PIP 额外参数", "dependency_pip_extra_args", "", width=48)
        row("PIP 超时秒数", "dependency_pip_timeout_seconds", "1800")
        row("FFmpeg 下载地址", "dependency_ffmpeg_url", "", width=48)
        row("更新清单 URL", "update_manifest_url", "", width=48)
        row("依赖检测摘要", "dependency_last_report", "", width=48)
        buttons(("检测/安装依赖", self._manual_dependency_check), ("提交反馈", self._open_feedback_url))

        section("API 账户与用途分配")
        ttk.Label(
            section_parent,
            text="先保存 API 账户，再为文本、图片等用途选择账户。一个账户可以有自己的 URL、Key、文本模型和图片模型。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(0, 4))

        subheading("默认 API 账户", "作为默认账户使用；文本和图片可在下方分别改选其他账户。")
        check("启用默认 API 账户", "ai_api_enabled")
        row("默认账户 Base URL", "ai_api_base_url", "")
        secret_row("默认账户 API Key", "ai_api_key", "")
        api_model_combo(
            "默认账户文本模型",
            "ai_api_text_model",
            "图片与提示词",
            "gemini-3.5-flash",
            TEXT_MODEL_OPTIONS,
        )
        api_model_combo(
            "默认账户图片模型",
            "ai_api_image_model",
            "图片与提示词",
            "gpt-image-2",
            IMAGE_MODEL_OPTIONS,
        )
        row("统一图片 API 请求宽", "ai_api_image_width", "1792")
        row("统一图片 API 请求高", "ai_api_image_height", "1008")
        buttons(
            ("检测默认文本 API", lambda: self._probe_api("unified_llm")),
            ("检测默认图片 API", lambda: self._probe_api("unified_image")),
        )

        subheading("API 账户库", "例如建“文本便宜站”和“图片便宜站”。模型跟随账户保存，后续只需在用途里选择账户。")
        combo("已启用账户数量", "relay_station_count", [str(index) for index in range(1, 7)], "3")
        relay_station_container = ttk.Frame(section_parent)
        relay_station_container.pack(fill=tk.X)
        self._relay_station_rows: list[ttk.Frame] = []
        for station_index in range(1, 7):
            station_rows = ttk.Frame(relay_station_container)
            self._relay_station_rows.append(station_rows)
            row(f"账户 {station_index} 名称", f"relay_station_{station_index}_name", f"账户 {station_index}", parent=station_rows)
            row(
                f"账户 {station_index} Base URL",
                f"relay_station_{station_index}_base_url",
                "",
                parent=station_rows,
            )
            secret_row(
                f"账户 {station_index} API Key",
                f"relay_station_{station_index}_api_key",
                "",
                parent=station_rows,
            )
            api_model_combo(f"账户 {station_index} 文本模型", f"relay_station_{station_index}_text_model", "图片与提示词", "", TEXT_MODEL_OPTIONS, parent=station_rows)
            api_model_combo(f"账户 {station_index} 图片模型", f"relay_station_{station_index}_image_model", "图片与提示词", "", IMAGE_MODEL_OPTIONS, parent=station_rows)
        self.vars["relay_station_count"].trace_add(
            "write", lambda *_args: self._refresh_relay_station_rows()
        )
        for station_index in range(1, 7):
            self.vars[f"relay_station_{station_index}_name"].trace_add(
                "write", lambda *_args: (self._refresh_relay_source_options(), self._refresh_api_route_summary())
            )
        self._refresh_relay_station_rows()

        subheading("读音审校的文本账户（可选）", "默认继承“文本账户”。只有读音审校要走不同文本账户时，才在这里单独选择。")
        check("使用独立读音审校 API", "pronunciation_dictionary_dedicated_api_enabled")
        relay_station_combo("读音审校 API 来源", "pronunciation_dictionary_relay_station")
        row("读音审校 Base URL/中转", "pronunciation_dictionary_base_url", "")
        secret_row("读音审校 API Key（可空＝统一）", "pronunciation_dictionary_api_key", "")
        api_model_combo(
            "词典文本模型",
            "pronunciation_dictionary_model",
            "读音审校",
            "gemini-3.5-flash",
            TEXT_MODEL_OPTIONS,
        )
        buttons(("检测读音审校 API", lambda: self._probe_api("pronunciation_dictionary")))

        tts_provider_options = ["edge", "voicevox", "voxcpm", "openai", "azure", "elevenlabs", "custom"]
        subheading("TTS 连接（仅使用 OpenAI / 自定义 TTS 时填写）")
        combo("TTS Provider", "tts_provider", tts_provider_options, "edge")
        relay_station_combo("TTS API 来源（OpenAI 兼容时）", "tts_relay_station")
        row("TTS Base URL/中转", "tts_base_url", "")
        secret_row("TTS API Key", "tts_api_key", "")
        api_model_combo(
            "TTS 模型名",
            "tts_model",
            "TTS",
            "tts-1",
            ["tts-1", "tts-1-hd", "gpt-4o-mini-tts"],
        )
        buttons(("检测 TTS API / 识别模型", lambda: self._probe_api("tts")))

        subheading("① 写文案、分镜和所有生图提示词（文本 API）")
        ttk.Label(
            section_parent,
            text="这一步是“写字”：洗稿、标题、分镜提示词、封面提示词都使用这里的文本账户，不会调用图片 API。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(0, 4))
        relay_station_combo("文本账户", "llm_relay_station")
        buttons(("检测文本 API", lambda: self._probe_api("llm")),)

        subheading("② 实际生成视频配图（图片 API）", "这一步才会按张计费生图；人设图、剧情参考图和封面默认全部继承此账户。")
        relay_station_combo("视频配图账户", "image_relay_station")
        # Keep legacy values intact for existing profiles, but do not expose
        # duplicate per-role URL/Key inputs in the simplified interface.
        for key, default in (
            ("llm_provider", "openai"),
            ("llm_base_url", ""),
            ("llm_api_key", ""),
            ("image_provider", "placeholder"),
            ("image_base_url", ""),
            ("image_api_key", ""),
        ):
            self.vars[key] = tk.StringVar(value=str(config.get(key, default)))

        row("图片 API 超时秒", "image_api_timeout_seconds", "300")
        self._unified_api_hidden_rows: list[ttk.Frame] = []
        subheading("③ 特殊图片的单独账户（可选）", "通常不要动：保持“默认账户”就是继承上面的“视频配图账户”。只有想让某一种图走不同图片站时才选。")
        relay_station_combo("人设参考图成图账户", "character_reference_relay_station")
        relay_station_combo("剧情参考图成图账户", "scene_reference_relay_station")
        role_api_container = ttk.Frame(section_parent)
        role_api_container.pack(fill=tk.X)
        role_api_rows = ttk.Frame(role_api_container)
        self._unified_api_hidden_rows.append(role_api_rows)
        combo("人设图 Provider", "character_reference_provider", ["same_as_image", "placeholder", "comfyui", "sdwebui", "openai", "replicate", "aliyun", "custom"], "same_as_image", parent=role_api_rows)
        row("人设图 Base URL/中转(可空=统一)", "character_reference_base_url", "", parent=role_api_rows)
        secret_row("人设图 API Key(可空=统一)", "character_reference_api_key", "", parent=role_api_rows)
        api_model_combo(
            "人设图模型名",
            "character_reference_model",
            "图片与提示词",
            "",
            IMAGE_MODEL_OPTIONS,
            parent=role_api_rows,
        )
        combo("剧情参考 Provider", "scene_reference_provider", ["same_as_image", "comfyui", "sdwebui", "openai", "custom"], "same_as_image", parent=role_api_rows)
        row("剧情参考 Base URL/中转(可空=统一)", "scene_reference_base_url", "", parent=role_api_rows)
        secret_row("剧情参考 API Key(可空=统一)", "scene_reference_api_key", "", parent=role_api_rows)
        api_model_combo(
            "剧情参考模型名",
            "scene_reference_model",
            "图片与提示词",
            "",
            IMAGE_MODEL_OPTIONS,
            parent=role_api_rows,
        )
        self.vars["ai_api_enabled"].trace_add("write", lambda *_args: self._refresh_unified_api_rows())
        self._refresh_unified_api_rows()
        buttons(
            ("检测图片 API", lambda: self._probe_api("image")),
            ("检测人设图 API", lambda: self._probe_api("character_reference")),
            ("检测剧情参考 API", lambda: self._probe_api("scene_reference")),
        )

        subheading("④ 封面：先写提示词，再实际生图")
        ttk.Label(
            section_parent,
            text="封面提示词＝文本账户生成（①）；封面图片＝默认继承视频配图账户（②）。下面的选择只影响“封面实际生图”，不影响提示词。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(0, 4))
        relay_station_combo("封面成图账户", "cover_relay_station")
        cover_api_container = ttk.Frame(section_parent)
        cover_api_container.pack(fill=tk.X)
        cover_api_rows = ttk.Frame(cover_api_container)
        self._unified_api_hidden_rows.append(cover_api_rows)
        combo("封面 Provider", "cover_provider", ["same_as_image", "placeholder", "comfyui", "sdwebui", "openai", "replicate", "aliyun", "custom"], "same_as_image", parent=cover_api_rows)
        row("封面 Base URL/中转(可空=统一)", "cover_base_url", "", parent=cover_api_rows)
        secret_row("封面 API Key(可空=统一)", "cover_api_key", "", parent=cover_api_rows)
        api_model_combo("封面模型名", "cover_model", "封面", "", IMAGE_MODEL_OPTIONS, parent=cover_api_rows)
        self._refresh_unified_api_rows()
        buttons(("检测封面 API", lambda: self._probe_api("cover")))

        route_summary = ttk.LabelFrame(section_parent, text="当前实际调用路线", padding=(8, 5))
        route_summary.pack(fill=tk.X, pady=(8, 2))
        self._api_route_summary_var = tk.StringVar()
        ttk.Label(route_summary, textvariable=self._api_route_summary_var, justify=tk.LEFT, wraplength=510).pack(anchor=tk.W)
        for key in (
            "llm_relay_station", "short_relay_station", "image_relay_station",
            "character_reference_relay_station", "scene_reference_relay_station", "cover_relay_station",
        ):
            variable = self.vars.get(key)
            if variable is not None:
                variable.trace_add("write", lambda *_args: self._refresh_api_route_summary())
        self._refresh_api_route_summary()

        subheading("批量与上传")
        row("外部 API 并发", "max_concurrent_external_api", "2")

        section("TTS")
        tts_provider_widget = synced_combo("TTS Provider", "tts_provider", tts_provider_options)
        combo("音色（自动检测）", "tts_voice", EDGE_MULTI_VOICES, config.tts_voice)
        tts_voice_widget = self.combo_widgets["tts_voice"]
        tts_voice_widget.configure(postcommand=self._schedule_tts_voice_dropdown_style)
        tts_voice_widget.bind("<<ComboboxSelected>>", self._on_tts_voice_selected, add="+")
        voice_status_line = ttk.Frame(section_parent)
        voice_status_line.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(voice_status_line, text="", width=18).pack(side=tk.LEFT)
        self._tts_voice_status_var = tk.StringVar(value="Edge 音色：等待自动检测…")
        self._tts_voice_status_label = ttk.Label(
            voice_status_line,
            textvariable=self._tts_voice_status_var,
            foreground="#666666",
            wraplength=390,
        )
        self._tts_voice_status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(
            voice_status_line,
            text="重新检测",
            command=lambda: self._start_edge_voice_detection(force=True),
        ).pack(side=tk.RIGHT, padx=(6, 0))
        self.combo_widgets["tts_provider"].bind(
            "<<ComboboxSelected>>", lambda _event: self._refresh_tts_voice_options(), add="+"
        )
        tts_provider_widget.bind(
            "<<ComboboxSelected>>", lambda _event: self._refresh_tts_voice_options(), add="+"
        )
        self._refresh_tts_voice_options()
        update_sticky = getattr(self, "_update_config_sticky_header", None)
        if update_sticky is not None:
            self.root.after_idle(update_sticky)
        row("语速", "tts_rate", "+0%")
        row("音量倍率", "tts_volume", "1.0")
        section_model_combo("TTS 模型名", "tts_model", "tts-1", ["tts-1", "tts-1-hd", "gpt-4o-mini-tts"])
        row("情感/指令", "tts_emotion", "")
        buttons(
            ("生成当前音色试听", self._generate_current_tts_audition),
            ("打开 TTS 试听文件夹", self._open_tts_audition_dir),
        )
        row("TTS 重试次数", "tts_retries", "3")
        row("TTS 单段超时秒", "tts_segment_timeout_seconds", "180")
        row("TTS 卡段提示秒", "tts_stall_fallback_seconds", "240")
        row("TTS 心跳日志秒", "tts_heartbeat_seconds", "30")
        check("TTS 持续重试直到成功", "tts_retry_until_success")
        check("TTS 波形校验", "tts_waveform_validation")
        row("TTS 最低 RMS dB", "tts_waveform_min_rms_db", "-55")
        row("TTS 最大静音比例", "tts_waveform_max_silence_ratio", "0.92")
        check("TTS 子进程隔离", "tts_subprocess_isolation")
        tuning_box = ttk.Frame(section_parent, relief=tk.GROOVE, borderwidth=1, padding=(6, 4))
        tuning_box.pack(fill=tk.X, pady=(8, 2))
        tuning_header = ttk.Frame(tuning_box)
        tuning_header.pack(fill=tk.X)
        tuning_title = ttk.Label(
            tuning_header,
            text="▶  VOICEVOX 高级调音（仅 VOICEVOX 生效）",
            font=(UI_FONT, UI_SMALL_FONT_SIZE, "bold"),
            cursor="hand2",
        )
        tuning_title.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tuning_content = ttk.Frame(tuning_box, padding=(8, 5, 0, 0))

        def toggle_voicevox_tuning(_event=None):
            if tuning_content.winfo_manager():
                tuning_content.pack_forget()
                tuning_title.configure(text="▶  VOICEVOX 高级调音（仅 VOICEVOX 生效）")
            else:
                tuning_content.pack(fill=tk.X)
                tuning_title.configure(text="▼  VOICEVOX 高级调音（仅 VOICEVOX 生效）")
            canvas.after_idle(lambda: canvas.configure(scrollregion=canvas.bbox("all")))
            return "break"

        tuning_header.bind("<Button-1>", toggle_voicevox_tuning)
        tuning_title.bind("<Button-1>", toggle_voicevox_tuning)
        ttk.Label(
            tuning_content,
            text="默认值更舒缓、停顿更自然。语速越低越慢；抑扬 1.0 为标准；停顿越高越长。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(0, 4))

        def tuning_row(label: str, key: str, default: str):
            line = ttk.Frame(tuning_content)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=18).pack(side=tk.LEFT)
            var = tk.StringVar(value=str(config.get(key, default)))
            ttk.Entry(line, textvariable=var, width=30).pack(side=tk.LEFT, fill=tk.X, expand=True)
            self.vars[key] = var

        tuning_row("语速倍率", "voicevox_speed_scale", "0.90")
        tuning_row("抑扬倍率", "voicevox_intonation_scale", "0.85")
        tuning_row("间隔长度倍率", "voicevox_pause_scale", "1.25")

        section("洗稿")
        check("AI 洗稿改写", "ai_rewrite_enabled")
        check("专名本地化/改名（任务内记忆）", "ai_rewrite_proper_noun_localization_enabled")
        ttk.Label(
            section_parent,
            text="开启后在当前任务内统一改写人名、地名等专名；中文仍输出中文，日语仍输出日语。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(0, 4))
        check("TTS 朗读净化（独立于洗稿开关）", "tts_clean_rewritten_text")
        row("洗稿批大小", "ai_rewrite_batch_chars", "3500")
        row("洗稿最短比例", "ai_rewrite_min_length_ratio", "0.75")
        row("洗稿最长比例", "ai_rewrite_max_length_ratio", "1.35")
        textrow("洗稿 Skill（可编辑）", "ai_rewrite_prompt", str(config.get("ai_rewrite_prompt", "")), height=5)

        section("自动 TTS 读音审校")
        ttk.Label(
            section_parent,
            text="开启后会按下方可编辑提示词自动生成读音词典：第一轮从全文提取，第二轮复核；在 TTS 前自动套用。仅修改 Edge / VOICEVOX 的朗读稿，字幕和原文不变。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(0, 4))
        check("自动生成读音词典并双重审校（TTS 前执行，会增加文本 API 用量）", "tts_auto_pronunciation_enabled")
        row("每篇最多采用读音词条", "tts_auto_pronunciation_max_terms", "300")
        textrow(
            "第一轮读音提取提示词",
            "pronunciation_dictionary_prompt",
            str(config.get("pronunciation_dictionary_prompt", "")),
            height=6,
        )

        subheading("可复用读音词库", "可选当前配置独立词库或所有选择“共用”的配置共用一份；本任务手动词典仍具有更高优先级。")
        check("启用可复用读音词库（推荐）", "tts_profile_pronunciation_enabled")
        combo("词库范围", "tts_pronunciation_dictionary_scope", ["独立词库（当前配置）", "共用词库（跨配置）"], "独立词库（当前配置）")
        ttk.Label(section_parent, text="独立＝当前配置专用（适合三国等人名多的题材）；共用＝跨配置共用（适合都市 BL、异世界等相近题材）。", foreground="#666", wraplength=520).pack(anchor=tk.W, pady=(0, 3))
        check("双重审校通过后自动写回所选词库", "tts_profile_pronunciation_auto_learn")
        self._profile_pronunciation_dictionary_status = tk.StringVar()
        ttk.Label(section_parent, textvariable=self._profile_pronunciation_dictionary_status, foreground="#666").pack(anchor=tk.W, pady=(0, 4))
        profile_dictionary_actions = ttk.Frame(section_parent)
        profile_dictionary_actions.pack(fill=tk.X, pady=(0, 5))
        ttk.Button(profile_dictionary_actions, text="编辑所选词库…", command=self._edit_profile_pronunciation_dictionary).pack(side=tk.LEFT)
        ttk.Button(profile_dictionary_actions, text="从本地任务汇总词典", command=self._import_tasks_into_profile_pronunciation_dictionary).pack(side=tk.LEFT, padx=(6, 0))
        self._refresh_profile_pronunciation_dictionary_status()

        section("图片与提示词")
        subheading("模型与提示词", "API 账户、模型和用途分配在“API 账户与用途分配”中管理。")
        row("分镜图宽", "image_width", "1792")
        row("分镜图高", "image_height", "1008")
        check("AI 人设分析", "character_analysis_enabled")
        row("人设分析最大字数", "character_analysis_max_chars", "12000")
        row("人设分析输出 tokens", "character_analysis_max_tokens", "1800")
        row("每图最多注入人物数", "character_analysis_max_characters_per_prompt", "4")
        check("每图固定带主角", "character_analysis_always_include_protagonists")
        textrow("人设分析提示词", "character_analysis_prompt", str(config.get("character_analysis_prompt", "")), height=5)
        check("剧情图注入视觉主题", "scene_inject_visual_theme")
        check("剧情图注入人物锁", "scene_inject_character_triggers")
        check("生成人设参考图", "character_reference_enabled")
        row("人设图 workflow(仅 ComfyUI)", "character_reference_workflow", "")
        row("人设图宽", "character_reference_width", "768")
        row("人设图高", "character_reference_height", "1024")
        row("最多人设图", "character_reference_max_count", "6")
        row("人设图提示词后缀", "character_reference_prompt_suffix", "")
        check("剧情图使用人设参考图", "scene_reference_enabled")
        row("剧情参考 workflow(仅 ComfyUI)", "scene_reference_workflow", "")
        row("剧情参考最大图数", "scene_reference_max_images", "2")
        textrow("视频图通用前缀", "llm_image_prompt_prefix", str(config.get("llm_image_prompt_prefix", "")), height=3)
        row("视频图风格后缀", "llm_image_style_suffix", "")
        textrow("视频图 AI 分析系统提示词", "llm_storyboard_prompt", str(config.get("llm_storyboard_prompt", "")), height=4)
        textrow("视频图 AI 分析用户模板", "llm_storyboard_user_template", str(config.get("llm_storyboard_user_template", "")), height=4)
        check("智能选择旁白高光点（不增加图片数）", "storyboard_highlight_enabled")
        check("按高光旁白调整换图时间", "storyboard_highlight_align_timeline")
        row("全篇背景分析最大字数", "storyboard_highlight_context_max_chars", "10000")
        row("每图高光最多连续段数", "storyboard_highlight_max_segments", "3")

        section("封面")
        check("自动生成封面", "cover_enabled")
        synced_check("检测系列动画", "series_animation_enabled")
        row("封面宽", "cover_width", "1792")
        row("封面高", "cover_height", "1008")
        row(
            "封面固定栏目文字",
            "cover_series_label_template",
            "支持 {source_episode}、{source_episode_range}、{source_episode_label}；留空则不固定显示",
        )
        textrow("封面固定模板", "cover_prompt_template", str(config.get("cover_prompt_template", "")), height=5)
        textrow("封面自定义提示词", "cover_custom_prompt", str(config.get("cover_custom_prompt", "")), height=3)
        textrow("封面 AI 分析提示词", "cover_ai_analysis_prompt", str(config.get("cover_ai_analysis_prompt", "")), height=4)
        textrow("封面完整方法（可编辑）", "cover_poster_method_prompt", str(config.get("cover_poster_method_prompt", "")), height=5)
        ttk.Button(
            section_parent,
            text="执行选中任务",
            command=self._regenerate_selected_covers,
            style="Primary.TButton",
        ).pack(anchor=tk.E, pady=(5, 14))

        section("画面节奏 / 视频")
        self._pacing_mode_labels = {
            "按时长": "by_duration",
            "按句子": "by_sentence",
            "按段落": "by_paragraph",
            "固定数量": "fixed_count",
        }
        self._pacing_mode_values_to_labels = {value: label for label, value in self._pacing_mode_labels.items()}
        pacing_line = ttk.Frame(section_parent)
        pacing_line.pack(fill=tk.X, pady=3)
        ttk.Label(pacing_line, text="配图模式", width=18).pack(side=tk.LEFT)
        saved_pacing_mode = str(config.get("pacing_mode", "by_duration"))
        pacing_var = tk.StringVar(value=self._pacing_mode_values_to_labels.get(saved_pacing_mode, "按时长"))
        pacing_widget = ttk.Combobox(
            pacing_line,
            textvariable=pacing_var,
            values=list(self._pacing_mode_labels),
            state="readonly",
        )
        pacing_widget.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.vars["pacing_mode"] = pacing_var
        self.combo_widgets["pacing_mode"] = pacing_widget
        row("每张图秒数", "pacing_seconds_per_image", "6")
        row("固定图片数", "pacing_fixed_count", "10")
        pacing_widget.bind("<<ComboboxSelected>>", lambda _event: self._refresh_pacing_mode_controls())
        self._refresh_pacing_mode_controls()
        row("视频宽", "video_width", "1920")
        row("视频高", "video_height", "1080")
        row("FPS", "video_fps", "30")
        combo("视频编码器", "video_encoder", ["libx264", "h264_videotoolbox", "h264_nvenc", "h264_qsv", "h264_amf"], "libx264")
        row("编码预设", "video_encoder_preset", "veryfast")
        row("编码质量", "video_encoder_quality", "20")
        combo("图片动作", "video_motion", ["随机", "上下移动", "左右移动", "向上推进", "向下推进", "向左推进", "向右推进", "轻微缩放", "静态"], "上下移动")
        combo("移动曲线", "video_motion_curve", ["ease", "linear"], "ease")
        row("移动周期秒(0=整段)", "video_motion_cycle_seconds", "0")
        combo("转场", "video_transition", ["随机", "none", "fade", "fadeblack", "fadewhite"], "none")
        row("转场秒数", "video_transition_duration", "0.4")
        check("长视频稳定模式", "video_long_mode")
        check("Ken Burns 移动特效", "ken_burns")
        combo("字幕位置", "video_subtitle_position", ["下边", "中间", "上边"], "下边")
        row("字幕字体", "video_subtitle_font", "Hiragino Mincho ProN")
        row("字幕字号", "video_subtitle_size", "48")
        row("字幕颜色", "video_subtitle_color", "#FFFFFF")
        row("描边颜色", "video_subtitle_outline_color", "#000000")
        row("描边宽度", "video_subtitle_outline", "4")
        row("阴影深度", "video_subtitle_shadow", "1")
        row("字幕边距", "video_subtitle_margin_v", "60")
        row("每行字数", "video_subtitle_chars_per_line", "24")
        row("最多行数", "video_subtitle_max_lines", "2")
        check("字幕粗体", "video_subtitle_bold")
        check("字幕斜体", "video_subtitle_italic")
        check("繁体字幕", "video_subtitle_traditional")
        buttons(("预览字幕样式", self._preview_subtitle))
        check("内嵌字幕（强制）", "video_subtitle")
        check("导出 SRT", "video_external_subtitle")

        section("Short 竖屏短视频")
        check("生成Short视频", "short_video_enabled")
        ttk.Label(
            section_parent,
            text="Short作为主视频的独立子产物保存到任务 shorts 目录；生成失败不会影响主视频完成或上传。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(0, 5))

        short_mode_labels = {
            "复用主视频前一分钟": "reuse_main",
            "独立制作": "independent",
        }
        short_mode_values = {value: label for label, value in short_mode_labels.items()}
        short_mode_line = ttk.Frame(section_parent)
        short_mode_line.pack(fill=tk.X, pady=3)
        ttk.Label(short_mode_line, text="制作模式", width=18).pack(side=tk.LEFT)
        short_mode_var = tk.StringVar(
            value=short_mode_values.get(str(config.get("short_video_mode", "reuse_main")), "复用主视频前一分钟")
        )
        ttk.Combobox(
            short_mode_line,
            textvariable=short_mode_var,
            values=list(short_mode_labels),
            state="readonly",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.vars["short_video_mode"] = short_mode_var
        self._short_video_mode_labels = short_mode_labels

        row("Short最长秒数", "short_video_duration_seconds", "58")
        row("Short视频宽", "short_video_width", "1080")
        row("Short视频高", "short_video_height", "1920")
        row("模糊背景强度", "short_video_blur_sigma", "28")
        ttk.Label(
            section_parent,
            text="模式一：截取主视频开头，中央原画保持比例；上下使用同画面放大、模糊、压暗的背景，不裁人物、不拉伸。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(3, 9))

        subheading("模式二 · Short文案")
        relay_station_combo("Short文案 API账户（可选）", "short_relay_station")
        self.vars["short_relay_station"].trace_add(
            "write", lambda *_args: self._refresh_api_route_summary()
        )
        check("标题阶段预生成Short文案", "short_video_prebuild_script_enabled")
        row("Short文案最大字数", "short_video_script_max_chars", "350")
        ttk.Label(
            section_parent,
            text="开启后，标题/概梗读取小说前、中、后段时，会在同一次文本模型请求中一起生成Short旁白并缓存；后续制作Short直接复用。350字通常可控制在一分钟以内。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(0, 5))
        row("文案最短秒数", "short_video_script_min_seconds", "45")
        row("文案最长秒数", "short_video_script_max_seconds", "58")
        textrow(
            "Short文案提示词",
            "short_video_script_prompt",
            str(config.get("short_video_script_prompt", "")),
            height=6,
        )

        subheading("模式二 · 竖屏插图")
        short_prompt_labels = {
            "沿用主视频提示词（本地只改尺寸）": "reuse_main",
            "重写Short专用提示词": "rewrite",
        }
        short_prompt_values = {value: label for label, value in short_prompt_labels.items()}
        short_prompt_line = ttk.Frame(section_parent)
        short_prompt_line.pack(fill=tk.X, pady=3)
        ttk.Label(short_prompt_line, text="插图提示词来源", width=18).pack(side=tk.LEFT)
        short_prompt_var = tk.StringVar(
            value=short_prompt_values.get(
                str(config.get("short_video_image_prompt_mode", "reuse_main")),
                "沿用主视频提示词（本地只改尺寸）",
            )
        )
        ttk.Combobox(
            short_prompt_line,
            textvariable=short_prompt_var,
            values=list(short_prompt_labels),
            state="readonly",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.vars["short_video_image_prompt_mode"] = short_prompt_var
        self._short_video_image_prompt_labels = short_prompt_labels
        row("竖屏插图数量", "short_video_image_count", "6")
        row("插图输出宽", "short_video_image_width", "1024")
        row("插图输出高", "short_video_image_height", "1792")
        textrow(
            "专用插图提示词",
            "short_video_image_prompt",
            str(config.get("short_video_image_prompt", "")),
            height=6,
        )
        textrow(
            "9:16附加词",
            "short_video_portrait_suffix",
            str(config.get("short_video_portrait_suffix", "")),
            height=3,
        )
        ttk.Label(
            section_parent,
            text="沿用模式不会调用文本AI：复制主视频 prompts.json，只在本地替换明确的16:9和横屏输出尺寸描述；人物、场景、动作、镜头和画风保持原样。实际生图接口宽高也会改为9:16。9:16附加词只用于“重写Short专用提示词”。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(3, 6))
        row("Short字幕字号", "short_video_subtitle_size", "58")
        row("Short字幕底边距", "short_video_subtitle_margin_v", "300")
        row("Short每行字数", "short_video_subtitle_chars_per_line", "13")
        row("Short字幕最多行", "short_video_subtitle_max_lines", "2")
        buttons(("为选中任务重新生成Short", self._regenerate_selected_shorts))

        section("批量与上传")
        synced_check("检测系列动画", "series_animation_enabled")
        check("自动生成标题/概梗候选", "short_title_enabled")
        row("候选标题数量", "marketing_title_count", "3")
        row("候选概要数量", "marketing_synopsis_count", "1")
        row("候选标签最少数量", "marketing_tag_min_count", "5")
        row("候选标签最多数量", "marketing_tag_max_count", "10")
        row("标题接口重试次数", "marketing_candidates_retry_attempts", "5")
        row("标题接口重试等待秒", "marketing_candidates_retry_delay_seconds", "60")
        check("标题与封面避开导入文本文件名", "marketing_avoid_source_filename_copy")
        textrow("标题/概梗提示词（可编辑）", "marketing_candidates_prompt", str(config.get("marketing_candidates_prompt", "")), height=7)
        check("首次启动自动检测", "hardware_autotune_enabled")
        row("硬件检测摘要", "hardware_autotune_summary", "", width=48)
        buttons(("检测电脑并自动配置并发", self._manual_hardware_autotune))
        row("同时任务数", "max_concurrent_jobs", "1")
        row("FFmpeg 并发", "max_concurrent_ffmpeg", "1")
        row("TTS 并行数", "max_parallel_tts", "2")
        row("图片并行数", "max_parallel_images", "2")
        row("视频片段并行数", "max_parallel_video_clips", "1")
        check("TTS 与图片并行", "pipeline_overlap_tts_images")
        check("生成后自动上传 YouTube", "upload_enabled")
        combo("上传方案", "browser_active_profile", _upload_profile_names(), str(config.get("browser_active_profile", "无创收精简流程")))
        check("上传全部启用方案", "browser_upload_all_profiles")
        combo("上传流程", "browser_flow", ["simple", "full"], "simple")
        combo("公开范围", "youtube_visibility", ["PRIVATE", "UNLISTED", "PUBLIC"], "PRIVATE")
        row("Chrome 账号资料", "browser_chrome_profile", "Default")
        buttons(("编辑频道上传方案", self._edit_upload_profiles_dialog))
        textrow("高级: 方案 JSON", "browser_profiles", str(config.get("browser_profiles", "[]")), height=5)
        row("上传标题模板", "youtube_title_template", "{candidate_title}")
        row("上传标题字数", "youtube_title_max_chars", "100")
        textrow("说明模板", "youtube_description", "", height=4)
        row("模板 Tags（仅 {tags} 使用）", "youtube_tags", "")
        row("上传政策", "browser_upload_policy", "BTRA")
        row("广告间隔秒", "browser_ad_interval", "60")
        row("广告起始秒", "browser_ad_start", "0")
        textrow("广告分级模板(JSON)", "browser_ad_suitability_template", str(config.get("browser_ad_suitability_template", "")), height=3)

        ttk.Label(
            section_parent,
            text="新任务上传时会从当前方案生成的候选标题中随机选择，并先按上传标题模板生成；若仍有字数空间，再补入模板中没有的内容标签。脚本绝不会自动加【朗读・小説】。{tags} 只引用“模板 Tags”。simple=无创收精简流程，full=完整创收/广告/分级流程。",
            foreground="#666",
            wraplength=520,
        ).pack(anchor=tk.W, pady=(4, 14))
        ttk.Button(
            section_parent,
            text="立即上传选中成片",
            command=self._upload_selected_completed_jobs,
            style="Primary.TButton",
        ).pack(anchor=tk.E, pady=(0, 14))

        def bind_config_mousewheel(widget):
            # Bind before the widget class handler so nested Text/Combo widgets
            # scroll the whole configuration page instead of swallowing the wheel.
            widget.bind("<MouseWheel>", scroll_config, add="+")
            widget.bind("<Button-4>", lambda event: scroll_config(event, -1), add="+")
            widget.bind("<Button-5>", lambda event: scroll_config(event, 1), add="+")
            for child in widget.winfo_children():
                bind_config_mousewheel(child)

        bind_config_mousewheel(canvas)
        bind_config_mousewheel(scroll)

        def scroll_config_under_pointer(event):
            """Catch trackpad/mouse scrolling anywhere over the config pane.

            Some Tk controls consume wheel events before their child bindings
            see them.  Checking the pointer against the canvas gives the whole
            visible settings area one predictable scrolling behaviour, without
            affecting the task list or other tabs.
            """
            x = event.x_root
            y = event.y_root
            left = canvas.winfo_rootx()
            top = canvas.winfo_rooty()
            if left <= x < left + canvas.winfo_width() and top <= y < top + canvas.winfo_height():
                return scroll_config(event)
            return None

        # This is a fallback for controls that do not pass wheel events to
        # their parent (notably some macOS Tk widgets).  Existing per-widget
        # bindings continue to handle the normal path first.
        self.root.bind_all("<MouseWheel>", scroll_config_under_pointer, add="+")
        self.root.bind_all("<Button-4>", scroll_config_under_pointer, add="+")
        self.root.bind_all("<Button-5>", scroll_config_under_pointer, add="+")
        self._config_canvas = canvas

    def _resolve_model_mirror_conflicts(self):
        """Choose one value when the central API model and section copy differ."""
        for key, mirror in getattr(self, "_model_mirrors", {}).items():
            api_var = mirror.get("api_var")
            section_var = mirror.get("section_var")
            if api_var is None or section_var is None:
                continue
            api_value = str(api_var.get() or "").strip()
            section_value = str(section_var.get() or "").strip()
            if api_value == section_value:
                api_var.set(api_value)
                section_var.set(section_value)
                continue

            # An empty field is treated as "not filled" and inherits the value
            # from the other location. Only two actual, different model names
            # require an explicit decision.
            if not api_value:
                chosen = section_value
            elif not section_value:
                chosen = api_value
            else:
                section_title = str(mirror.get("section_title") or "原配置分组")
                label = str(mirror.get("label") or key)
                use_api_value = messagebox.askyesno(
                    "模型设置不一致",
                    f"检测到“{label}”在两处填写得不一样：\n\n"
                    f"API 设置与 Key：{api_value}\n"
                    f"{section_title}：{section_value}\n\n"
                    f"选择“是”使用 API 设置中的模型；\n"
                    f"选择“否”使用 {section_title} 中的模型。",
                    icon="warning",
                    parent=self.root,
                )
                chosen = api_value if use_api_value else section_value
            api_var.set(chosen)
            section_var.set(chosen)

    def _config_key_sets(self):
        int_keys = {
            "pacing_fixed_count", "video_width", "video_height", "video_fps",
            "video_encoder_quality", "ai_rewrite_batch_chars",
            "ai_api_image_width", "ai_api_image_height", "image_width", "image_height",
            "character_analysis_max_chars", "character_analysis_max_tokens",
            "character_analysis_max_characters_per_prompt",
            "storyboard_highlight_context_max_chars", "storyboard_highlight_max_segments",
            "character_reference_width", "character_reference_height", "character_reference_max_count",
            "scene_reference_max_images",
            "image_api_timeout_seconds", "tts_segment_timeout_seconds", "tts_stall_fallback_seconds",
            "tts_heartbeat_seconds", "tts_retries", "tts_auto_pronunciation_max_terms",
            "max_concurrent_jobs", "max_concurrent_external_api", "max_concurrent_ffmpeg",
            "max_parallel_tts", "max_parallel_images", "max_parallel_video_clips",
            "browser_ad_interval", "browser_ad_start", "dependency_pip_timeout_seconds",
            "cover_width", "cover_height", "cover_title_size",
            "video_subtitle_size", "video_subtitle_margin_v", "video_subtitle_margin_lr",
            "video_subtitle_chars_per_line", "video_subtitle_max_lines",
            "short_title_min_chars", "short_title_max_chars",
            "marketing_title_count", "marketing_synopsis_count",
            "marketing_tag_min_count", "marketing_tag_max_count", "youtube_title_max_chars",
            "script_schedule_interval_hours",
            "short_video_duration_seconds", "short_video_width", "short_video_height",
            "short_video_script_min_seconds", "short_video_script_max_seconds",
            "short_video_script_max_chars",
            "short_video_image_count", "short_video_image_width", "short_video_image_height",
            "short_video_subtitle_size", "short_video_subtitle_margin_v",
            "short_video_subtitle_chars_per_line", "short_video_subtitle_max_lines",
            "relay_station_count", "llm_relay_station", "short_relay_station", "image_relay_station",
            "tts_relay_station", "pronunciation_dictionary_relay_station",
            "cover_relay_station", "character_reference_relay_station", "scene_reference_relay_station",
        }
        float_keys = {
            "tts_volume", "tts_waveform_min_rms_db", "tts_waveform_max_silence_ratio",
            "ai_rewrite_min_length_ratio", "ai_rewrite_max_length_ratio",
            "voicevox_speed_scale", "voicevox_intonation_scale", "voicevox_pause_scale",
            "pacing_seconds_per_image", "video_motion_cycle_seconds",
            "video_transition_duration", "cover_title_area_ratio",
            "video_subtitle_outline", "video_subtitle_shadow", "video_subtitle_spacing",
            "short_video_blur_sigma",
        }
        bool_keys = {
            "video_long_mode", "ken_burns", "video_subtitle", "video_external_subtitle", "video_subtitle_traditional",
            "upload_enabled", "cover_enabled", "video_subtitle_bold", "video_subtitle_italic",
            "short_title_enabled", "pipeline_overlap_tts_images", "ai_rewrite_enabled",
            "ai_rewrite_proper_noun_localization_enabled",
            "character_analysis_enabled", "character_analysis_always_include_protagonists",
            "character_reference_enabled", "scene_inject_visual_theme", "scene_inject_character_triggers",
            "storyboard_highlight_enabled", "storyboard_highlight_align_timeline",
            "scene_reference_enabled", "ai_api_enabled",
            "tts_retry_until_success", "tts_waveform_validation", "tts_subprocess_isolation",
            "tts_clean_rewritten_text", "tts_auto_pronunciation_enabled",
            "tts_profile_pronunciation_enabled", "tts_profile_pronunciation_auto_learn",
            "pronunciation_dictionary_dedicated_api_enabled",
            "hardware_autotune_enabled",
            "dependency_check_on_startup", "dependency_auto_install_python",
            "dependency_auto_install_ffmpeg", "dependency_auto_install_browser",
            "update_check_on_startup", "browser_upload_all_profiles",
            "youtube_schedule_enabled",
            "series_animation_enabled",
            "short_video_enabled",
            "short_video_prebuild_script_enabled",
        }
        return int_keys, float_keys, bool_keys

    def _apply_config_form(self, save_profile: bool = True) -> str:
        self._resolve_model_mirror_conflicts()
        int_keys, float_keys, bool_keys = self._config_key_sets()
        for key, var in self.vars.items():
            value = var.get()
            if key == "pacing_mode":
                value = getattr(self, "_pacing_mode_labels", {}).get(str(value), str(value))
            elif key == "tts_pronunciation_dictionary_scope":
                value = "shared" if str(value).startswith("共用") else "profile"
            elif key == "short_video_mode":
                value = getattr(self, "_short_video_mode_labels", {}).get(str(value), str(value))
            elif key == "short_video_image_prompt_mode":
                value = getattr(self, "_short_video_image_prompt_labels", {}).get(str(value), str(value))
            elif key == "tts_voice":
                # The dropdown label is numbered for humans; never persist the
                # label itself as an Edge/VOICEVOX/OpenAI voice identifier.
                value = _tts_voice_id(value)
            if key in bool_keys:
                value = str(value) == "开启"
            elif key in int_keys:
                try:
                    value = int(float(value))
                except Exception:
                    value = int(config.get(key, 0) or 0)
            elif key in float_keys:
                try:
                    value = float(value)
                except Exception:
                    value = float(config.get(key, 0) or 0)
            elif key in API_KEY_FIELDS:
                value = clean_api_key(value)
            config.set(key, value)
        config.set("video_subtitle", True)
        if "video_subtitle" in self.vars:
            self.vars["video_subtitle"].set("开启")
        contract = marketing_contract(config.as_dict())
        for key, value in (
            ("marketing_title_count", contract["title_count"]),
            ("marketing_synopsis_count", contract["synopsis_count"]),
            ("marketing_tag_min_count", contract["tag_min_count"]),
            ("marketing_tag_max_count", contract["tag_max_count"]),
        ):
            config.set(key, value)
            if key in self.vars:
                self.vars[key].set(str(value))
        profile_var = getattr(self, "profile_var", None)
        profile_name = str(profile_var.get() if profile_var is not None else "配置1").strip() or "配置1"
        config.set("active_profile", profile_name)
        if save_profile:
            profile_name = config.save_profile(profile_name)
            if hasattr(self, "profile_var"):
                self.profile_var.set(profile_name)
            if hasattr(self, "profile_combo"):
                self.profile_combo.configure(values=config.list_profiles())
        config.save()
        return profile_name

    def _save_profile(self):
        profile_name = self._apply_config_form(save_profile=True)
        messagebox.showinfo("已保存", f"已保存到配置方案：{profile_name}")

    def _show_profile_context_menu(self, event):
        self._profile_context_menu.tk_popup(event.x_root, event.y_root)

    def _export_personal_config(self):
        destination = filedialog.asksaveasfilename(
            title="导出完整个人配置",
            defaultextension=personal_config_package.PERSONAL_CONFIG_EXTENSION,
            filetypes=[("个人配置包", "*.novelvideoconfig")],
        )
        if not destination:
            return
        try:
            self._apply_config_form(save_profile=True)
            path = personal_config_package.export_personal_config_package(Path(destination))
        except Exception as exc:
            messagebox.showerror("导出个人配置失败", str(exc), parent=self.root)
            return
        messagebox.showinfo(
            "个人配置已导出",
            f"已创建：{path.name}\n\n此文件包含 API Key 和浏览器登录状态，请仅自己保管。",
            parent=self.root,
        )

    def _import_personal_config(self, path: Path | None = None):
        if path is None:
            selected = filedialog.askopenfilename(
                title="导入个人配置",
                filetypes=[("个人配置包", "*.novelvideoconfig")],
            )
            if not selected:
                return
            path = Path(selected)
        try:
            info = personal_config_package.inspect_personal_config_package(path)
        except Exception as exc:
            messagebox.showerror("无法导入个人配置", str(exc), parent=getattr(self, "root", None))
            return
        if not messagebox.askyesno(
            "安装个人配置",
            f"要安装「{path.name}」吗？\n\n其中包含 API Key、浏览器登录状态和 {info['profile_count']} 个配置方案。"
            "\n当前个人配置会先自动备份。",
            parent=getattr(self, "root", None),
        ):
            return
        try:
            result = personal_config_package.install_personal_config_package(path)
            config.load()
            self._refresh_config_form()
        except Exception as exc:
            messagebox.showerror("导入个人配置失败", str(exc), parent=getattr(self, "root", None))
            return
        messagebox.showinfo(
            "个人配置已安装",
            f"原配置备份在：{result['backup_dir']}\n\n请重启 GUI 后再使用浏览器上传。",
            parent=getattr(self, "root", None),
        )

    def _create_profile(self):
        suggested = config.suggest_profile_name()
        raw_name = simpledialog.askstring(
            "新增配置",
            "请输入新配置名称。\n新配置会复制当前界面中的设置：",
            initialvalue=suggested,
            parent=self.root,
        )
        if raw_name is None:
            return
        profile_name = str(raw_name).strip()
        if not profile_name:
            messagebox.showwarning("名称无效", "配置名称不能为空。")
            return
        invalid_chars = sorted(set(profile_name) & set('<>:"/\\|?*'))
        if invalid_chars or any(ord(ch) < 32 for ch in profile_name):
            messagebox.showwarning("名称无效", "配置名称不能包含以下字符：< > : \" / \\ | ? *")
            return
        if profile_name.strip(" .") != profile_name or len(profile_name) > 80:
            messagebox.showwarning("名称无效", "配置名称不能以空格或句点结尾，且最多为 80 个字符。")
            return
        if profile_name in config.list_profiles():
            messagebox.showwarning("名称已存在", f"配置方案「{profile_name}」已经存在，请换一个名称。")
            return

        try:
            self._apply_config_form(save_profile=False)
            config.set("active_profile", profile_name)
            created = config.save_profile(profile_name)
            config.save()
            self.profile_var.set(created)
            self.profile_combo.configure(values=config.list_profiles())
            messagebox.showinfo("新增成功", f"已复制当前设置并创建配置方案：{created}")
        except Exception as exc:
            messagebox.showerror("新增失败", str(exc))

    def _delete_profile(self):
        profile_name = str(self.profile_var.get()).strip() or "配置1"
        profiles = config.list_profiles()
        if profile_name not in profiles:
            messagebox.showwarning("无法删除", "当前输入的配置尚未保存，请先保存或从列表中选择一个配置。")
            return
        if len(profiles) <= 1:
            messagebox.showwarning("无法删除", "至少需要保留一个配置方案。")
            return
        if not messagebox.askyesno(
            "删除配置",
            f"确定删除配置方案「{profile_name}」吗？\n\n此操作无法撤销。",
            parent=self.root,
        ):
            return
        try:
            deleted, loaded = config.delete_profile(profile_name)
            self._refresh_config_form()
            self.profile_var.set(loaded)
            self.profile_combo.configure(values=config.list_profiles())
            messagebox.showinfo("已删除", f"已删除「{deleted}」，当前已切换到「{loaded}」。")
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc))

    def _apply_profile_to_selected_jobs(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在任务列表多选任务，再套用方案。")
            return
        profile_name = str(self.profile_var.get()).strip() or "配置1"
        try:
            applied_profile, count = pr.apply_profile_to_jobs(ids, profile_name)
        except Exception as exc:
            messagebox.showerror("套用方案失败", str(exc))
            return
        self._refresh_jobs()
        messagebox.showinfo(
            "已套用方案",
            f"已将「{applied_profile}」固定到 {count} 个任务。\n\n"
            "这些任务之后自动排队启动时，会继续使用各自固定的方案。",
        )

    def _on_profile_selected(self, _event=None):
        """Apply the profile immediately when it is chosen from the drop-down."""
        self._load_profile(show_confirmation=False)

    def _load_profile(self, *, show_confirmation: bool = True):
        profile_var = getattr(self, "profile_var", None)
        profile_name = str(profile_var.get() if profile_var is not None else "配置1").strip() or "配置1"
        try:
            loaded = config.load_profile(profile_name)
            config.save()
            self._refresh_config_form()
            self._refresh_profile_pronunciation_dictionary_status()
            if hasattr(self, "profile_var"):
                self.profile_var.set(loaded)
            if hasattr(self, "profile_combo"):
                self.profile_combo.configure(values=config.list_profiles())
            if show_confirmation:
                messagebox.showinfo("已加载", f"已切换到配置方案：{loaded}")
        except Exception as exc:
            messagebox.showerror("加载失败", str(exc))

    def _refresh_config_form(self):
        _, _, bool_keys = self._config_key_sets()
        for key, var in self.vars.items():
            value = config.get(key, "")
            if key in bool_keys:
                var.set("开启" if bool(value) else "关闭")
            elif key == "pacing_mode":
                var.set(getattr(self, "_pacing_mode_values_to_labels", {}).get(str(value), "按时长"))
            elif key == "short_video_mode":
                labels = {v: k for k, v in getattr(self, "_short_video_mode_labels", {}).items()}
                var.set(labels.get(str(value), "复用主视频前一分钟"))
            elif key == "short_video_image_prompt_mode":
                labels = {v: k for k, v in getattr(self, "_short_video_image_prompt_labels", {}).items()}
                var.set(labels.get(str(value), "沿用主视频提示词（本地只改尺寸）"))
            elif key == "tts_pronunciation_dictionary_scope":
                var.set("共用词库（跨配置）" if str(value) == "shared" else "独立词库（当前配置）")
            else:
                var.set(str(value))
        self._refresh_pacing_mode_controls()
        self._refresh_relay_station_rows()
        self._refresh_unified_api_rows()
        for key, mirror in getattr(self, "_model_mirrors", {}).items():
            section_var = mirror.get("section_var")
            if section_var is not None:
                section_var.set(str(config.get(key, "")))
        self._refresh_tts_voice_options()

    def _refresh_relay_station_rows(self):
        """Show only the relay endpoint slots included in the enabled count."""
        rows = getattr(self, "_relay_station_rows", [])
        if not rows:
            return
        try:
            enabled_count = int(self.vars["relay_station_count"].get())
        except (KeyError, TypeError, ValueError, tk.TclError):
            enabled_count = 1
        enabled_count = max(1, min(len(rows), enabled_count))
        self._refresh_relay_source_options(enabled_count)
        for index, station_rows in enumerate(rows, start=1):
            if index <= enabled_count:
                if not station_rows.winfo_manager():
                    station_rows.pack(fill=tk.X)
            else:
                station_rows.pack_forget()

    def _relay_account_choices(self, enabled_count: int) -> list[str]:
        """Build human-readable account choices while persisting only its number."""
        choices = ["默认账户"]
        for index in range(1, enabled_count + 1):
            name = self._ui_value(f"relay_station_{index}_name", f"账户 {index}")
            choices.append(f"账户 {index} · {name or f'账户 {index}'}")
        return choices

    def _api_account_label(self, selection_key: str, *, inherit: str = "默认 API 账户") -> str:
        """Human-readable effective account for the route summary, never a URL/key."""
        try:
            selected = int(self._ui_value(selection_key, "0") or 0)
        except (TypeError, ValueError):
            selected = 0
        if selected <= 0:
            return inherit
        return self._ui_value(f"relay_station_{selected}_name", f"账户 {selected}") or f"账户 {selected}"

    def _refresh_api_route_summary(self):
        var = getattr(self, "_api_route_summary_var", None)
        if var is None:
            return
        text = self._api_account_label("llm_relay_station")
        short = self._api_account_label("short_relay_station", inherit=f"继承文本账户（{text}）")
        images = self._api_account_label("image_relay_station")
        character = self._api_account_label("character_reference_relay_station", inherit=f"继承视频配图（{images}）")
        reference = self._api_account_label("scene_reference_relay_station", inherit=f"继承视频配图（{images}）")
        cover = self._api_account_label("cover_relay_station", inherit=f"继承视频配图（{images}）")
        var.set(
            f"文本：{text}（洗稿、标题、分镜、所有生图提示词、封面提示词）\n"
            f"Short文案：{short}\n"
            f"视频配图：{images}\n"
            f"人设参考图：{character}　剧情参考图：{reference}\n"
            f"封面提示词：{text}　封面实际成图：{cover}"
        )

    def _refresh_relay_source_options(self, enabled_count: int | None = None):
        """Keep source pickers limited to relay stations that are enabled."""
        if enabled_count is None:
            try:
                enabled_count = int(self.vars["relay_station_count"].get())
            except (KeyError, TypeError, ValueError, tk.TclError):
                enabled_count = 1
        enabled_count = max(1, min(6, enabled_count))
        choices = self._relay_account_choices(enabled_count)
        for key in (
            "llm_relay_station", "short_relay_station", "image_relay_station", "tts_relay_station",
            "pronunciation_dictionary_relay_station", "cover_relay_station",
            "character_reference_relay_station", "scene_reference_relay_station",
        ):
            widget = getattr(self, "combo_widgets", {}).get(key)
            var = getattr(self, "vars", {}).get(key)
            if widget is None or var is None:
                continue
            try:
                selected = int(var.get() or 0)
            except (TypeError, ValueError, tk.TclError):
                selected = 0
            widget.configure(values=choices)
            if not 1 <= selected <= enabled_count:
                var.set("0")
                widget.set(choices[0])

    def _refresh_unified_api_rows(self):
        """Keep per-role API credentials out of sight while unified API is on."""
        rows = getattr(self, "_unified_api_hidden_rows", [])
        unified_enabled = self._ui_enabled("ai_api_enabled", True)
        for row_group in rows:
            if unified_enabled:
                row_group.pack_forget()
            elif not row_group.winfo_manager():
                row_group.pack(fill=tk.X)

    def _refresh_pacing_mode_controls(self):
        """Grey out image-count fields that do not apply to the selected mode."""
        mode_label = str(self.vars.get("pacing_mode").get() if self.vars.get("pacing_mode") else "")
        mode = getattr(self, "_pacing_mode_labels", {}).get(mode_label, mode_label)
        seconds = getattr(self, "entry_widgets", {}).get("pacing_seconds_per_image")
        fixed_count = getattr(self, "entry_widgets", {}).get("pacing_fixed_count")
        if seconds is not None:
            seconds.configure(state="normal" if mode == "by_duration" else "disabled")
        if fixed_count is not None:
            fixed_count.configure(state="normal" if mode == "fixed_count" else "disabled")

    def _ui_value(self, key: str, default: str = "") -> str:
        var = self.vars.get(key)
        return str(var.get() if var is not None else config.get(key, default) or "").strip()

    def _ui_enabled(self, key: str, default: bool = False) -> bool:
        var = self.vars.get(key)
        if var is not None:
            return str(var.get()) == "开启"
        return bool(config.get(key, default))

    def _ui_unified_api_enabled(self) -> bool:
        return self._ui_enabled("ai_api_enabled", True) and bool(
            self._ui_value("ai_api_base_url") or self._ui_value("ai_api_key")
        )

    def _ui_relay_station_connection(self, selection_key: str) -> tuple[str, str]:
        try:
            selected = int(self._ui_value(selection_key, "0") or 0)
            count = max(0, min(6, int(self._ui_value("relay_station_count", "0") or 0)))
        except (TypeError, ValueError):
            return "", ""
        if not 1 <= selected <= count:
            return "", ""
        return (
            self._ui_value(f"relay_station_{selected}_base_url"),
            self._ui_value(f"relay_station_{selected}_api_key"),
        )

    def _effective_llm_probe_args(self, *, force_unified: bool = False) -> dict:
        provider = self._ui_value("llm_provider", "openai").lower()
        base_url = self._ui_value("llm_base_url")
        api_key = self._ui_value("llm_api_key")
        model = self._ui_value("llm_model")
        if force_unified and provider not in {"openai", "custom", "deepseek", "gemini"}:
            provider = "openai"
        if (force_unified or self._ui_unified_api_enabled()) and provider in {"openai", "custom", "deepseek", "gemini"}:
            base_url = self._ui_value("ai_api_base_url") or base_url
            api_key = self._ui_value("ai_api_key") or api_key
            model = self._ui_value("ai_api_text_model") or model
        station_base_url, station_api_key = self._ui_relay_station_connection("llm_relay_station")
        if station_base_url or station_api_key:
            provider = "openai"
            base_url = station_base_url or base_url
            api_key = station_api_key or api_key
            selected = int(self._ui_value("llm_relay_station", "0") or 0)
            model = self._ui_value(f"relay_station_{selected}_text_model") or self._ui_value("llm_model") or model
        return {"provider": provider, "base_url": base_url, "api_key": api_key, "model": model}

    def _effective_pronunciation_dictionary_probe_args(self) -> dict:
        args = self._effective_llm_probe_args()
        if not self._ui_enabled("pronunciation_dictionary_dedicated_api_enabled", False):
            return args
        return {
            "provider": args["provider"],
            "base_url": self._ui_value("pronunciation_dictionary_base_url") or args["base_url"],
            "api_key": self._ui_value("pronunciation_dictionary_api_key") or args["api_key"],
            "model": self._ui_value("pronunciation_dictionary_model") or args["model"],
        }

    def _effective_image_probe_args(self, kind: str = "image", *, force_unified: bool = False) -> dict:
        if kind == "cover":
            provider = self._ui_value("cover_provider", "same_as_image")
            base_url = self._ui_value("cover_base_url")
            api_key = self._ui_value("cover_api_key")
            model = self._ui_value("cover_model")
        elif kind == "character_reference":
            provider = self._ui_value("character_reference_provider", "same_as_image")
            base_url = self._ui_value("character_reference_base_url")
            api_key = self._ui_value("character_reference_api_key")
            model = self._ui_value("character_reference_model")
        elif kind == "scene_reference":
            provider = self._ui_value("scene_reference_provider", "same_as_image")
            base_url = self._ui_value("scene_reference_base_url")
            api_key = self._ui_value("scene_reference_api_key")
            model = self._ui_value("scene_reference_model")
        else:
            provider = self._ui_value("image_provider", "placeholder")
            base_url = self._ui_value("image_base_url")
            api_key = self._ui_value("image_api_key")
            model = self._ui_value("image_model")

        if provider in {"", "same_as_image", "同配图", "同图片"}:
            provider = self._ui_value("image_provider", "placeholder")
            base_url = base_url or self._ui_value("image_base_url")
            api_key = api_key or self._ui_value("image_api_key")
            model = model or self._ui_value("image_model")

        if force_unified or self._ui_unified_api_enabled():
            # Keep probes on the exact same route as real generation: when the
            # unified switch is on, scene, cover and reference images all use
            # the OpenAI-compatible unified endpoint.
            provider = "openai"
            base_url = self._ui_value("ai_api_base_url") or base_url
            api_key = self._ui_value("ai_api_key") or api_key
            model = self._ui_value("ai_api_image_model") or model
        selection_key = {
            "cover": "cover_relay_station",
            "character_reference": "character_reference_relay_station",
            "scene_reference": "scene_reference_relay_station",
        }.get(kind, "image_relay_station")
        station_base_url, station_api_key = self._ui_relay_station_connection(selection_key)
        if station_base_url or station_api_key:
            provider = "openai"
            base_url = station_base_url or base_url
            api_key = station_api_key or api_key
            selected = int(self._ui_value(selection_key, "0") or 0)
            model = self._ui_value(f"relay_station_{selected}_image_model") or self._ui_value("image_model") or model
        return {"provider": provider, "base_url": base_url, "api_key": api_key, "model": model}

    def _emit_dependency_startup_logs(self):
        lines = []
        try:
            if report_to_lines is not None:
                lines = report_to_lines(_DEPENDENCY_STARTUP_REPORT)
            else:
                lines = list(_DEPENDENCY_STARTUP_REPORT.get("logs") or [])
        except Exception:
            lines = list(_DEPENDENCY_STARTUP_REPORT.get("logs") or [])
        for line in lines[-12:]:
            self._append_probe_log(str(line))
        self._refresh_config_form()

    def _maybe_start_dependency_check(self):
        if not bool(config.get("dependency_check_on_startup", True)):
            return
        self._run_dependency_check(silent=True)

    def _manual_dependency_check(self):
        try:
            self._apply_config_form(save_profile=False)
        except Exception:
            pass
        self._run_dependency_check(silent=False)

    def _open_feedback_url(self):
        try:
            self._apply_config_form(save_profile=False)
        except Exception:
            pass
        url = str(config.get("feedback_issue_url", "") or "").strip()
        if not url:
            messagebox.showwarning("未配置反馈入口", "请先填写反馈入口 URL。")
            return
        try:
            webbrowser.open(url)
        except Exception as exc:
            messagebox.showerror("无法打开反馈入口", str(exc))

    def _run_dependency_check(self, *, silent: bool):
        if ensure_dependencies is None:
            messagebox.showerror("依赖检测不可用", str(_DEPENDENCY_STARTUP_REPORT.get("summary", "依赖检测模块加载失败")))
            return
        if self._dependency_check_running:
            if not silent:
                messagebox.showinfo("依赖检测", "依赖检测正在运行，请稍等。")
            return
        self._dependency_check_running = True
        self._append_probe_log("[依赖检测] 正在检测 Python 包 / FFmpeg / Chrome / 上传脚本...")

        def worker():
            try:
                report = ensure_dependencies(scope="full")
            except Exception as exc:
                self.root.after(0, lambda exc=exc: self._show_dependency_check_error(exc, silent))
                return
            self.root.after(0, lambda: self._show_dependency_check_result(report, silent))

        threading.Thread(target=worker, daemon=True).start()

    def _show_dependency_check_error(self, exc: Exception, silent: bool):
        self._dependency_check_running = False
        self._append_probe_log(f"[依赖检测] 失败：{exc}")
        if not silent:
            messagebox.showerror("依赖检测失败", str(exc))

    def _show_dependency_check_result(self, report: dict, silent: bool):
        self._dependency_check_running = False
        self._refresh_config_form()
        lines = report_to_lines(report) if report_to_lines is not None else list(report.get("logs") or [])
        for line in lines[-18:]:
            self._append_probe_log(str(line))
        summary = str(report.get("summary") or "依赖检测完成")
        if not silent:
            if bool(report.get("ok")):
                messagebox.showinfo("依赖检测完成", summary)
            else:
                messagebox.showwarning("依赖仍有异常", summary)

    def _maybe_start_hardware_autotune(self):
        if not bool(config.get("hardware_autotune_enabled", True)):
            return
        self._run_hardware_autotune(force=False, silent=True)

    def _maybe_check_update_on_startup(self):
        if not bool(config.get("update_check_on_startup", True)):
            return
        if not str(config.get("update_manifest_url", "") or "").strip():
            return

        def worker():
            try:
                from app.updater import check_for_update

                info = check_for_update(config)
            except Exception as exc:
                self.root.after(0, lambda exc=exc: self._append_probe_log(f"[软件更新] 检查失败：{exc}"))
                return
            if info:
                self.root.after(0, lambda: self._notify_update_available(info))

        threading.Thread(target=worker, daemon=True).start()

    def _notify_update_available(self, info):
        self._append_probe_log(f"[软件更新] 发现新版本 v{info.version}")
        tab = getattr(self, "update_tab", None)
        if tab is not None:
            tab.check_done(info)
            nb = getattr(self, "_right_notebook", None)
            if nb is not None:
                nb.select(tab.frame)
        messagebox.showinfo("发现新版本", f"发现新版本 v{info.version}，可在「软件更新」页下载。")

    def _manual_hardware_autotune(self):
        try:
            self._apply_config_form(save_profile=False)
        except Exception:
            pass
        self._run_hardware_autotune(force=True, silent=False)

    def _run_hardware_autotune(self, *, force: bool, silent: bool):
        if not silent or not bool(config.get("hardware_autotune_done", False)):
            self._append_probe_log("[硬件检测] 正在扫描 CPU / 内存 / 显卡 / FFmpeg 硬编能力...")

        def worker():
            try:
                changed, result = run_startup_autotune(force=force)
            except Exception as exc:
                self.root.after(0, lambda exc=exc: self._show_hardware_autotune_error(exc, silent))
                return
            self.root.after(0, lambda: self._show_hardware_autotune_result(changed, result, silent))

        threading.Thread(target=worker, daemon=True).start()

    def _show_hardware_autotune_error(self, exc: Exception, silent: bool):
        text = f"[硬件检测] 失败：{exc}"
        self._append_probe_log(text)
        if not silent:
            messagebox.showerror("硬件检测失败", str(exc))

    def _show_hardware_autotune_result(self, changed: bool, result: dict, silent: bool):
        if silent and str(result.get("status") or "") in {"disabled", "skipped"}:
            return
        self._refresh_config_form()
        if hasattr(self, "profile_combo"):
            self.profile_combo.configure(values=config.list_profiles())
        message = str(result.get("message") or result.get("status") or "硬件检测完成")
        suffix = "已更新配置。" if changed else "配置已是推荐值。"
        self._append_probe_log(f"[硬件检测] {message} {suffix}")
        if not silent:
            messagebox.showinfo("硬件检测完成", f"{message}\n\n{suffix}")

    def _probe_api(self, kind: str):
        title = {
            "tts": "TTS API",
            "llm": "分镜 LLM",
            "unified_llm": "统一文本 API",
            "unified_image": "统一图片 API",
            "pronunciation_dictionary": "生词词典 API",
            "image": "图片 API",
            "cover": "封面 API",
            "character_reference": "人设图 API",
            "scene_reference": "剧情参考 API",
        }.get(kind, "API")
        self._append_probe_log(f"[API检测] {title} 检测中...")

        def worker():
            try:
                if kind == "tts":
                    result = probe_tts(
                        provider=self._ui_value("tts_provider", "edge"),
                        base_url=self._ui_value("tts_base_url"),
                        api_key=self._ui_value("tts_api_key"),
                        voice=_tts_voice_id(self._ui_value("tts_voice")),
                        model=self._ui_value("tts_model"),
                    )
                elif kind == "llm":
                    args = self._effective_llm_probe_args()
                    result = probe_llm(
                        provider=args["provider"],
                        base_url=args["base_url"],
                        api_key=args["api_key"],
                        model=args["model"],
                    )
                elif kind == "unified_llm":
                    args = self._effective_llm_probe_args(force_unified=True)
                    result = probe_llm(
                        provider=args["provider"],
                        base_url=args["base_url"],
                        api_key=args["api_key"],
                        model=args["model"],
                    )
                elif kind == "pronunciation_dictionary":
                    args = self._effective_pronunciation_dictionary_probe_args()
                    result = probe_llm(
                        provider=args["provider"],
                        base_url=args["base_url"],
                        api_key=args["api_key"],
                        model=args["model"],
                    )
                elif kind == "unified_image":
                    args = self._effective_image_probe_args("image", force_unified=True)
                    result = probe_image(
                        provider=args["provider"],
                        base_url=args["base_url"],
                        api_key=args["api_key"],
                        model=args["model"],
                        name="统一图片 API",
                    )
                elif kind == "image":
                    args = self._effective_image_probe_args("image")
                    result = probe_image(
                        provider=args["provider"],
                        base_url=args["base_url"],
                        api_key=args["api_key"],
                        model=args["model"],
                        name="图片 API",
                    )
                elif kind == "cover":
                    args = self._effective_image_probe_args("cover")
                    result = probe_image(
                        provider=args["provider"],
                        base_url=args["base_url"],
                        api_key=args["api_key"],
                        model=args["model"],
                        name="封面 API",
                    )
                elif kind == "character_reference":
                    args = self._effective_image_probe_args("character_reference")
                    result = probe_image(
                        provider=args["provider"],
                        base_url=args["base_url"],
                        api_key=args["api_key"],
                        model=args["model"],
                        name="人设图 API",
                    )
                elif kind == "scene_reference":
                    args = self._effective_image_probe_args("scene_reference")
                    result = probe_image(
                        provider=args["provider"],
                        base_url=args["base_url"],
                        api_key=args["api_key"],
                        model=args["model"],
                        name="剧情参考 API",
                    )
                else:
                    raise ValueError(f"unknown probe kind: {kind}")
            except Exception as exc:
                self.root.after(0, lambda exc=exc: messagebox.showerror("API 检测失败", redact_secret_text(exc)))
                return
            self.root.after(0, lambda: self._show_probe_result(kind, result))

        threading.Thread(target=worker, daemon=True).start()

    def _generate_current_tts_audition(self):
        """Generate one sample without blocking Tk, grouped by provider."""
        provider = self._ui_value("tts_provider", "edge").lower()
        if provider == "voicevox":
            messagebox.showinfo("VOICEVOX 试听", "VOICEVOX 请直接在 VOICEVOX 软件中试听，本程序不重复生成。")
            return
        try:
            self._apply_config_form(save_profile=False)
            base_url, api_key = pr._tts_route_settings()
            voice = _tts_voice_id(self._ui_value("tts_voice"))
            if not voice:
                raise ValueError("请先选择或填写音色")
            args = {
                "provider": provider,
                "voice": voice,
                "rate": self._ui_value("tts_rate", "+0%"),
                "api_key": api_key,
                "base_url": base_url,
                "model": self._ui_value("tts_model", "tts-1"),
                "emotion": self._ui_value("tts_emotion"),
                "volume": self._ui_value("tts_volume", "1.0"),
                "extra": dict(config.get("tts_extra", {}) or {}),
            }
        except Exception as exc:
            messagebox.showerror("无法生成试听", redact_secret_text(exc))
            return

        self._append_probe_log(f"[TTS试听] 正在生成 provider={provider} voice={voice} ...")

        def worker():
            try:
                path, duration = generate_audition(**args)
            except Exception as exc:
                self.root.after(
                    0,
                    lambda exc=exc: messagebox.showerror("TTS 试听失败", redact_secret_text(exc)),
                )
                self.root.after(0, lambda exc=exc: self._append_probe_log(f"[TTS试听] 失败：{redact_secret_text(exc)}"))
                return
            self.root.after(0, lambda: self._finish_tts_audition(path, duration))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_tts_audition(self, path: Path, duration: float):
        self._append_probe_log(f"[TTS试听] 已生成 {path}（{duration:.1f} 秒）")
        messagebox.showinfo("TTS 试听已生成", f"已保存到：\n{path}\n\n时长：{duration:.1f} 秒")
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            elif sys.platform == "win32":
                __import__("os").startfile(str(path))
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception:
            pass

    def _open_tts_audition_dir(self):
        AUDITION_ROOT.mkdir(parents=True, exist_ok=True)
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(AUDITION_ROOT)])
            elif sys.platform == "win32":
                __import__("os").startfile(str(AUDITION_ROOT))
            else:
                subprocess.Popen(["xdg-open", str(AUDITION_ROOT)])
        except Exception as exc:
            messagebox.showerror("打开试听文件夹失败", str(exc))

    def _append_probe_log(self, text: str):
        try:
            self.log_text.insert(tk.END, redact_secret_text(text).rstrip() + "\n")
            self.log_text.see(tk.END)
        except Exception:
            pass

    def _refresh_tts_voice_options(self):
        """Keep the voice picker meaningful for the currently selected TTS."""
        provider = self._ui_value("tts_provider").strip().lower()
        widget = self.combo_widgets.get("tts_voice")
        var = self.vars.get("tts_voice")
        if widget is None or var is None:
            return
        current = _tts_voice_id(self._ui_value("tts_voice"))
        if provider == "voicevox":
            choices = VOICEVOX_FREQUENT_VOICES
            self._set_tts_voice_status("VOICEVOX 音色由本地服务提供。", ok=True)
        elif provider == "voxcpm":
            choices = voxcpm_voice_choices()
            current = voxcpm_voice_display(current)
            model_var = self.vars.get("tts_model")
            current_model = self._ui_value("tts_model").strip()
            if model_var is not None and current_model in {"", "tts-1", "tts-1-hd", "gpt-4o-mini-tts"}:
                model_var.set(VOXCPM_DEFAULT_MODEL)
            self._set_tts_voice_status("VoxCPM2 收藏音色：本地 MPS 单路生成，首次使用会下载模型。", ok=True)
        elif provider == "edge":
            choices = edge_voice_choices(self._edge_available_voices, current)
            if self._edge_available_voices is None and not self._edge_voice_probe_running:
                self.root.after_idle(self._start_edge_voice_detection)
            elif self._edge_available_voices is not None:
                if current not in self._edge_available_voices:
                    replacement = preferred_available_edge_voice(current, self._edge_available_voices)
                    if replacement:
                        current = replacement
                        self._last_valid_edge_voice = replacement
                unavailable_count = len(set(EDGE_MULTI_VOICES).difference(self._edge_available_voices))
                self._set_tts_voice_status(
                    f"Edge 当前可用 {len(self._edge_available_voices)} 个音色；"
                    f"{unavailable_count} 个内置旧音色已置灰且不可选择。",
                    ok=True,
                )
        else:
            choices = EDGE_MULTI_VOICES
            self._set_tts_voice_status("当前 Provider 的音色可通过上方“检测 TTS API”刷新。", ok=True)
        displayed_choices = _numbered_tts_voice_choices(choices)
        widget.configure(values=displayed_choices)
        displayed_current = _tts_voice_display_value(current, displayed_choices)
        if displayed_current in displayed_choices:
            var.set(displayed_current)
        elif displayed_choices:
            var.set(displayed_choices[0])

    def _set_tts_voice_status(self, text: str, *, ok: bool | None = None):
        status_var = getattr(self, "_tts_voice_status_var", None)
        status_label = getattr(self, "_tts_voice_status_label", None)
        if status_var is not None:
            status_var.set(text)
        if status_label is not None:
            color = "#267A3E" if ok is True else ("#A33A2B" if ok is False else "#666666")
            status_label.configure(foreground=color)

    def _start_edge_voice_detection(self, force: bool = False):
        """Refresh Edge voices without blocking the Tk event loop."""
        if self._edge_voice_probe_running:
            return
        if self._edge_available_voices is not None and not force:
            return
        self._edge_voice_probe_running = True
        self._edge_voice_probe_error = ""
        self._set_tts_voice_status("Edge 音色：正在检测本机当前可用列表…")

        def worker():
            try:
                voices = discover_edge_voices()
                if not voices:
                    raise RuntimeError("Edge 返回了空音色列表")
            except Exception as exc:
                self.root.after(0, lambda exc=exc: self._finish_edge_voice_detection([], exc))
                return
            self.root.after(0, lambda voices=voices: self._finish_edge_voice_detection(voices, None))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_edge_voice_detection(self, voices: list[str], error: Exception | None):
        self._edge_voice_probe_running = False
        if error is not None:
            self._edge_voice_probe_error = redact_secret_text(error)
            self._set_tts_voice_status(
                f"Edge 音色检测失败：{self._edge_voice_probe_error}；未将任何音色判为不可用。",
                ok=False,
            )
            self._append_probe_log(f"[Edge TTS] 音色检测失败：{self._edge_voice_probe_error}")
            return

        self._edge_voice_probe_error = ""
        self._edge_available_voices = set(voices)
        current = _tts_voice_id(self._ui_value("tts_voice"))
        replacement = preferred_available_edge_voice(current, self._edge_available_voices)
        if self._ui_value("tts_provider").lower() == "edge" and current not in self._edge_available_voices:
            if replacement:
                self.vars["tts_voice"].set(replacement)
                self._last_valid_edge_voice = replacement
                self._append_probe_log(
                    f"[Edge TTS] 配置音色 {current or '(空)'} 当前不可用，已切换为 {replacement}。"
                )
        elif current in self._edge_available_voices:
            self._last_valid_edge_voice = current
        self._refresh_tts_voice_options()
        unavailable_count = len(set(EDGE_MULTI_VOICES).difference(self._edge_available_voices))
        self._set_tts_voice_status(
            f"Edge 当前可用 {len(self._edge_available_voices)} 个音色；{unavailable_count} 个内置旧音色已置灰且不可选择。",
            ok=True,
        )
        self._style_tts_voice_dropdown()

    def _schedule_tts_voice_dropdown_style(self):
        # ttk populates its internal Listbox only after postcommand returns.
        if self._ui_value("tts_provider").lower() == "voxcpm":
            self._refresh_tts_voice_options()
        self.root.after_idle(self._style_tts_voice_dropdown)

    def _style_tts_voice_dropdown(self):
        """Grey unavailable Edge entries in ttk's native pop-down listbox."""
        if self._ui_value("tts_provider").lower() != "edge" or self._edge_available_voices is None:
            return
        widget = self.combo_widgets.get("tts_voice")
        if widget is None:
            return
        try:
            popdown = widget.tk.call("ttk::combobox::PopdownWindow", str(widget))
            listbox = f"{popdown}.f.l"
            default_foreground = widget.tk.call(listbox, "cget", "-foreground")
            default_select_foreground = widget.tk.call(listbox, "cget", "-selectforeground")
            for index, voice in enumerate(widget.cget("values")):
                unavailable = _tts_voice_id(voice) not in self._edge_available_voices
                widget.tk.call(
                    listbox,
                    "itemconfigure",
                    index,
                    "-foreground",
                    "#9A9A9A" if unavailable else default_foreground,
                    "-selectforeground",
                    "#9A9A9A" if unavailable else default_select_foreground,
                )
        except tk.TclError:
            # Some platform themes do not expose per-item styling. Selection
            # blocking below still guarantees that an unavailable item cannot
            # become the saved voice.
            return

    def _on_tts_voice_selected(self, _event=None):
        if self._ui_value("tts_provider").lower() != "edge" or self._edge_available_voices is None:
            return
        selected = _tts_voice_id(self._ui_value("tts_voice"))
        if selected in self._edge_available_voices:
            self._last_valid_edge_voice = selected
            return
        replacement = preferred_available_edge_voice(
            self._last_valid_edge_voice,
            self._edge_available_voices,
        )
        if replacement:
            self.vars["tts_voice"].set(replacement)
        self.root.after_idle(
            lambda selected=selected: messagebox.showwarning(
                "Edge 音色不可用",
                f"{selected} 不在 Edge 当前返回的可用列表中，无法选择。\n\n"
                "灰色音色可能已被微软下线，请选择正常颜色的音色。",
                parent=self.root,
            )
        )

    def _show_probe_result(self, kind: str, result):
        text = result.to_text()
        tts_provider = self._ui_value("tts_provider").lower() if kind == "tts" else ""
        if kind == "tts" and tts_provider == "edge" and result.models:
            self._finish_edge_voice_detection(result.models, None)
        target_key = {
            "llm": "llm_model",
            "unified_llm": "ai_api_text_model",
            "unified_image": "ai_api_image_model",
            "pronunciation_dictionary": "pronunciation_dictionary_model",
            "image": "image_model",
            "cover": "cover_model",
            "character_reference": "character_reference_model",
            "scene_reference": "scene_reference_model",
        }.get(kind)
        if kind == "tts" and tts_provider in {"openai", "custom"}:
            target_key = "tts_model"
        elif kind == "tts" and tts_provider in {"edge", "elevenlabs", "voxcpm"}:
            target_key = "tts_voice"
        if target_key and result.models:
            widget = self.combo_widgets.get(target_key)
            if widget is not None and not (kind == "tts" and tts_provider == "edge"):
                widget.configure(values=result.models)
            text += f"\n\n已识别 {len(result.models)} 个候选，已更新 {target_key} 下拉列表。"
        current_value = self._ui_value(target_key) if target_key else ""
        should_fill = (
            target_key
            and result.suggested_model
            and (
                not current_value
                or (bool(result.models) and current_value not in result.models)
            )
        )
        if should_fill:
            var = self.vars.get(target_key)
            if var is not None:
                var.set(result.suggested_model)
                text += f"\n\n已自动填入 {target_key}: {result.suggested_model}"
        self._append_probe_log(text)
        self._show_probe_result_window("API 检测通过" if result.ok else "API 检测未通过", text, ok=result.ok)

    def _show_probe_result_window(self, title: str, text: str, *, ok: bool):
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("760x560")
        win.minsize(520, 340)
        try:
            win.transient(self.root)
        except Exception:
            pass

        outer = ttk.Frame(win, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)
        status = "状态：通过" if ok else "状态：未通过/需检查"
        ttk.Label(
            outer,
            text=f"{status}。模型列表已放在下面，可滚动查看；按钮固定在窗口底部。",
            foreground="#26733f" if ok else "#9a5b00",
            wraplength=700,
        ).pack(anchor=tk.W, pady=(0, 8))

        box = scrolledtext.ScrolledText(outer, wrap=tk.WORD, font=(MONO_FONT, UI_SMALL_FONT_SIZE), height=24)
        box.pack(fill=tk.BOTH, expand=True)
        box.insert("1.0", redact_secret_text(text))
        box.configure(state=tk.DISABLED)

        btns = ttk.Frame(outer)
        btns.pack(fill=tk.X, pady=(8, 0))

        def copy_text():
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(redact_secret_text(text))
            except Exception:
                pass

        ttk.Button(btns, text="复制结果", command=copy_text).pack(side=tk.LEFT)
        ttk.Button(btns, text="关闭", style="Primary.TButton", command=win.destroy).pack(side=tk.RIGHT)
        try:
            win.bind("<Escape>", lambda _event: win.destroy())
            win.focus_set()
        except Exception:
            pass

    def _edit_upload_profiles_dialog(self):
        raw_profiles = self._ui_value("browser_profiles", str(config.get("browser_profiles", "[]") or "[]"))
        profiles = _parse_upload_profiles(raw_profiles)
        current = {"idx": -1}
        busy = {"selecting": False}

        def known_chrome_profiles() -> list[str]:
            """Offer only Chrome profiles used by this configuration's schemes.

            Old browser directories and other saved configurations must not
            crowd this picker.  The combobox remains editable for a new Google
            login (for example kinko2); no login data is deleted here.
            """
            names: set[str] = set()
            for item in profiles:
                value = str(item.get("chrome_profile") or "").strip()
                if value:
                    names.add(value)
            try:
                current_value = str(chrome_var.get() or "").strip()
                if current_value:
                    names.add(current_value)
            except NameError:
                pass
            return sorted(names, key=str.lower) or ["Default"]

        win = tk.Toplevel(self.root)
        win.title("频道上传方案")
        win.geometry("980x620")
        win.minsize(820, 500)
        try:
            win.transient(self.root)
        except Exception:
            pass

        # This dialog contains more fields than fit on smaller Mac displays.
        # Put its normal layout in a canvas so the bottom save button remains
        # reachable instead of being clipped below the screen.
        scroll_host = ttk.Frame(win)
        scroll_host.pack(fill=tk.BOTH, expand=True)
        dialog_canvas = tk.Canvas(scroll_host, highlightthickness=0, borderwidth=0)
        dialog_scrollbar = ttk.Scrollbar(scroll_host, orient=tk.VERTICAL, command=dialog_canvas.yview)
        dialog_canvas.configure(yscrollcommand=dialog_scrollbar.set)
        dialog_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        dialog_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        root = ttk.Frame(dialog_canvas, padding=10)
        root_window = dialog_canvas.create_window((0, 0), window=root, anchor=tk.NW)

        def refresh_dialog_scrollregion(_event=None):
            dialog_canvas.configure(scrollregion=dialog_canvas.bbox("all"))

        def resize_dialog_content(event):
            # Keep the familiar full-height layout on large screens, while
            # allowing a smaller viewport to scroll through the same layout.
            dialog_canvas.itemconfigure(root_window, width=event.width, height=max(600, root.winfo_reqheight()))
            refresh_dialog_scrollregion()

        def scroll_dialog_with_wheel(event):
            delta = getattr(event, "delta", 0)
            if delta:
                dialog_canvas.yview_scroll(-1 if delta > 0 else 1, "units")
                return "break"

        root.bind("<Configure>", refresh_dialog_scrollregion)
        dialog_canvas.bind("<Configure>", resize_dialog_content)
        # Binding on the dialog's toplevel also receives wheel events from its
        # child controls, without affecting other application windows.
        win.bind("<MouseWheel>", scroll_dialog_with_wheel)

        top = ttk.Frame(root)
        top.pack(fill=tk.X, pady=(0, 8))
        multi_var = tk.StringVar(value=self._ui_value("browser_upload_all_profiles", "关闭"))
        ttk.Label(top, text="上传模式").pack(side=tk.LEFT)
        ttk.Combobox(top, textvariable=multi_var, values=["关闭", "开启"], state="readonly", width=8).pack(side=tk.LEFT, padx=(6, 16))
        ttk.Label(top, text="关闭时只上传当前频道；开启时按左侧顺序上传全部启用频道。", foreground="#666").pack(side=tk.LEFT)

        pane = ttk.PanedWindow(root, orient=tk.HORIZONTAL)
        pane.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(pane)
        right = ttk.Frame(pane)
        pane.add(left, weight=1)
        pane.add(right, weight=3)

        ttk.Label(left, text="频道列表", font=(UI_FONT, UI_HEADING_FONT_SIZE, "bold")).pack(anchor=tk.W)
        list_wrap = ttk.Frame(left)
        list_wrap.pack(fill=tk.BOTH, expand=True, pady=(4, 6))
        list_scroll = ttk.Scrollbar(list_wrap, orient=tk.VERTICAL)
        list_xscroll = ttk.Scrollbar(list_wrap, orient=tk.HORIZONTAL)
        profile_list = tk.Listbox(
            list_wrap, height=16, exportselection=False,
            yscrollcommand=list_scroll.set, xscrollcommand=list_xscroll.set,
        )
        list_scroll.configure(command=profile_list.yview)
        list_xscroll.configure(command=profile_list.xview)
        list_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        list_xscroll.pack(side=tk.BOTTOM, fill=tk.X)
        profile_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        left_btns = ttk.Frame(left)
        left_btns.pack(fill=tk.X)

        active_row = ttk.Frame(left)
        active_row.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(active_row, text="当前频道").pack(side=tk.LEFT)
        active_var = tk.StringVar(value=self._ui_value("browser_active_profile", profiles[0]["name"] if profiles else ""))
        active_combo = ttk.Combobox(active_row, textvariable=active_var, state="readonly", width=18)
        active_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))

        action_box = ttk.LabelFrame(left, text="频道操作", padding=6)
        action_box.pack(fill=tk.X, pady=(8, 0))
        status = ttk.Label(left, text="", foreground="#555", wraplength=260)
        status.pack(fill=tk.X, pady=(8, 0))

        settings_tabs = ttk.Notebook(right)
        settings_tabs.pack(fill=tk.BOTH, expand=True)
        form = ttk.Frame(settings_tabs, padding=(0, 2, 0, 0))
        schedule_form = ttk.Frame(settings_tabs, padding=10)
        script_schedule_form = ttk.Frame(settings_tabs, padding=10)
        settings_tabs.add(form, text="上传方案")
        settings_tabs.add(schedule_form, text="油管内定时")
        settings_tabs.add(script_schedule_form, text="脚本内定时")

        def row(label: str):
            line = ttk.Frame(form)
            line.pack(fill=tk.X, pady=3)
            ttk.Label(line, text=label, width=16, anchor=tk.E).pack(side=tk.LEFT)
            return line

        name_var = tk.StringVar()
        enabled_var = tk.StringVar(value="开启")
        mode_var = tk.StringVar(value="immediate")
        direct_enabled_var = tk.StringVar(value="开启")
        line = row("直接发布")
        direct_enabled_widget = ttk.Combobox(
            line, textvariable=direct_enabled_var, values=["关闭", "开启"], state="readonly", width=8
        )
        direct_enabled_widget.pack(side=tk.LEFT, padx=(6, 6))
        ttk.Label(line, text="制作完成后立即上传；与两种定时方式互斥", foreground="#777").pack(side=tk.LEFT)

        line = row("频道名称")
        ttk.Entry(line, textvariable=name_var, width=28).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))
        ttk.Combobox(line, textvariable=enabled_var, values=["开启", "关闭"], state="readonly", width=8).pack(side=tk.LEFT)

        chrome_var = tk.StringVar()
        line = row("Chrome 资料")
        chrome_picker = ttk.Combobox(
            line, textvariable=chrome_var, values=known_chrome_profiles(), width=28
        )
        chrome_picker.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 6))

        def refresh_chrome_profiles():
            chrome_picker.configure(values=known_chrome_profiles())

        ttk.Button(line, text="刷新", command=refresh_chrome_profiles).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(line, text="选择已登录账号；也可输入新资料名", foreground="#777").pack(side=tk.LEFT)

        youtube_channel_id_var = tk.StringVar()
        youtube_channel_name_var = tk.StringVar()
        line = row("已绑定频道")
        ttk.Label(line, textvariable=youtube_channel_name_var, width=24, anchor=tk.W).pack(side=tk.LEFT, padx=(6, 6))
        ttk.Label(line, textvariable=youtube_channel_id_var, foreground="#777", anchor=tk.W).pack(side=tk.LEFT)

        flow_var = tk.StringVar(value="simple")
        line = row("上传流程")
        ttk.Radiobutton(line, text="精简：跳过创收/广告/分级", variable=flow_var, value="simple").pack(side=tk.LEFT, padx=(6, 12))
        ttk.Radiobutton(line, text="完整：政策/创收/广告/分级", variable=flow_var, value="full").pack(side=tk.LEFT)

        visibility_var = tk.StringVar(value=UPLOAD_VISIBILITY_LABELS["PRIVATE"])
        line = row("公开范围")
        visibility_widget = ttk.Combobox(
            line,
            textvariable=visibility_var,
            values=list(UPLOAD_VISIBILITY_VALUES.keys()),
            state="readonly",
            width=22,
        )
        visibility_widget.pack(side=tk.LEFT, padx=(6, 0))

        title_var = tk.StringVar()
        line = row("标题模板")
        ttk.Entry(line, textvariable=title_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))

        series_title_var = tk.StringVar()
        line = row("系列共通标题")
        ttk.Entry(line, textvariable=series_title_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))
        ttk.Label(line, text="可留空；例如《某某小说》", foreground="#777").pack(side=tk.LEFT, padx=(6, 0))

        series_format_var = tk.StringVar(value="第{episode}话")
        line = row("分集格式")
        ttk.Entry(line, textvariable=series_format_var, width=22).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Label(line, text="支持 {episode}、{total}；例如 上篇 / 第{episode}集", foreground="#777").pack(side=tk.LEFT, padx=(6, 0))

        series_episode_var = tk.StringVar(value="")
        series_total_var = tk.StringVar(value="")
        line = row("当前集 / 总集")
        ttk.Entry(line, textvariable=series_episode_var, width=8).pack(side=tk.LEFT, padx=(6, 4))
        ttk.Label(line, text="/", foreground="#777").pack(side=tk.LEFT)
        ttk.Entry(line, textvariable=series_total_var, width=8).pack(side=tk.LEFT, padx=(4, 0))

        line = row("说明模板")
        desc_text = tk.Text(line, height=4, wrap=tk.WORD, font=(UI_FONT, UI_SMALL_FONT_SIZE))
        desc_text.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))

        policy_var = tk.StringVar(value="BTRA")
        line = row("上传政策")
        policy_entry = ttk.Combobox(line, textvariable=policy_var, values=["BTRA"], state="normal", width=24)
        policy_entry.pack(side=tk.LEFT, padx=(6, 6))
        policy_tip = ttk.Label(line, text="仅完整流程使用，例如 BTRA", foreground="#777")
        policy_tip.pack(side=tk.LEFT)

        ad_interval_var = tk.StringVar(value="60")
        ad_start_var = tk.StringVar(value="0")
        line = row("广告位")
        ad_interval_entry = ttk.Entry(line, textvariable=ad_interval_var, width=8)
        ad_interval_entry.pack(side=tk.LEFT, padx=(6, 4))
        ttk.Label(line, text="秒间隔，起始").pack(side=tk.LEFT)
        ad_start_entry = ttk.Entry(line, textvariable=ad_start_var, width=8)
        ad_start_entry.pack(side=tk.LEFT, padx=(4, 4))
        ttk.Label(line, text="秒，仅完整流程使用", foreground="#777").pack(side=tk.LEFT)

        line = row("广告分级模板")
        ad_text = tk.Text(line, height=7, wrap=tk.NONE, font=(MONO_FONT, UI_SMALL_FONT_SIZE))
        ad_text.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0))

        hint = ttk.Label(
            form,
            text="标题模板可用：{candidate_title}（随机候选）、{short_title}、{clean_title}、{title}、{intro}、{author}、{tags}、{job_id}、{source_episode}（从文件名“第X期”识别）、{source_episode_range}（从“(115-120)”识别为第115話～第120話）。模板文字优先，剩余字数才补内容标签；脚本绝不会自动加【朗読・小説】。",
            foreground="#666",
            wraplength=640,
        )
        hint.pack(anchor=tk.W, pady=(5, 0), padx=(120, 0))

        ttk.Label(schedule_form, text="油管内定时", font=(UI_FONT, UI_HEADING_FONT_SIZE, "bold")).pack(anchor=tk.W)
        ttk.Label(
            schedule_form,
            text="与任务列表右键的“油管内定时”使用完全相同的设置窗口：选择配置、频道方案、登录账号，并逐个设置视频的年月日时分。",
            foreground="#666", wraplength=620,
        ).pack(anchor=tk.W, pady=(4, 12))
        schedule_batch_btn = ttk.Button(schedule_form, text="设置选中任务的油管内定时")
        schedule_batch_btn.pack(anchor=tk.W)

        ttk.Label(script_schedule_form, text="脚本内定时", font=(UI_FONT, UI_HEADING_FONT_SIZE, "bold")).pack(anchor=tk.W)
        ttk.Label(
            script_schedule_form,
            text="与任务列表右键的“脚本内定时”使用完全相同的设置窗口：选择配置、频道方案、登录账号，并逐个设置视频的年月日时分。",
            foreground="#666", wraplength=620,
        ).pack(anchor=tk.W, pady=(4, 12))
        script_schedule_batch_btn = ttk.Button(script_schedule_form, text="设置选中任务的脚本内定时")
        script_schedule_batch_btn.pack(anchor=tk.W)

        form_btns = ttk.Frame(right)
        form_btns.pack(fill=tk.X, pady=(8, 0))

        def set_status(text: str, color: str = "#555"):
            status.configure(text=text, foreground=color)

        def profile_line(profile: dict) -> str:
            enabled = "启用" if profile.get("enabled", True) else "停用"
            flow = "精简" if profile.get("flow") == "simple" else "完整"
            mode = {"immediate": "直接", "youtube": "油管定时", "script": "脚本定时"}.get(
                str(profile.get("publish_mode") or "immediate"), "直接"
            )
            chrome_name = str(profile.get("chrome_profile") or "Default")
            # Keep the actual Chrome directory unchanged so its Google login
            # survives; this short label is only for the narrow channel list.
            if chrome_name == "Channel-Koi-Shitagaki":
                chrome_name = "kinko1"
            return f"{profile.get('name', '')} | {chrome_name} | {enabled} | {mode} | {flow}"

        def refresh_flow_ui(*_args):
            full = flow_var.get() == "full"
            state = tk.NORMAL if full else tk.DISABLED
            for widget in (policy_entry, ad_interval_entry, ad_start_entry):
                widget.configure(state=state)
            ad_text.configure(state=state)
            policy_tip.configure(foreground="#777" if full else "#aaa")

        flow_var.trace_add("write", refresh_flow_ui)

        mode_switch = {"busy": False}

        def refresh_schedule_ui(*_args):
            # Both scheduling tabs now reuse the task-list context-menu dialog.
            # Their controls must remain available even when this channel is
            # currently set to direct publishing, because the dialog chooses
            # the target configuration and channel itself.
            direct_enabled_var.set("开启" if mode_var.get() == "immediate" else "关闭")
            schedule_batch_btn.configure(state=tk.NORMAL)
            script_schedule_batch_btn.configure(state=tk.NORMAL)
            visibility_widget.configure(state="readonly")

        def request_mode(target: str, variable: tk.StringVar):
            if mode_switch["busy"]:
                return
            current_mode = mode_var.get()
            requested_on = variable.get() == "开启"
            if requested_on and current_mode != target:
                labels = {"immediate": "直接发布", "youtube": "油管内定时", "script": "脚本内定时"}
                if not messagebox.askyesno(
                    "切换发布方式",
                    f"当前频道正在使用“{labels.get(current_mode, current_mode)}”。\n\n"
                    f"确定切换至“{labels[target]}”吗？切换后其他冲突设置会被锁定。",
                    parent=win,
                ):
                    refresh_schedule_ui()
                    return
                mode_var.set(target)
                if target in {"youtube", "script"}:
                    multi_var.set("关闭")
                    active_var.set(name_var.get().strip())
            elif not requested_on and current_mode == target:
                if target == "immediate":
                    refresh_schedule_ui()
                    return
                if not messagebox.askyesno(
                    "关闭定时发布",
                    "关闭当前定时方式后，将切换为“直接发布”。确定吗？",
                    parent=win,
                ):
                    refresh_schedule_ui()
                    return
                mode_var.set("immediate")
            refresh_schedule_ui()

        direct_enabled_widget.bind("<<ComboboxSelected>>", lambda _event: request_mode("immediate", direct_enabled_var))

        def rebuild(select_idx: int | None = None):
            busy["selecting"] = True
            profile_list.delete(0, tk.END)
            names = []
            for profile in profiles:
                profile_list.insert(tk.END, profile_line(profile))
                names.append(str(profile.get("name") or ""))
            active_combo.configure(values=names)
            if active_var.get() not in names and names:
                active_var.set(names[0])
            if select_idx is not None and profiles:
                select_idx = max(0, min(select_idx, len(profiles) - 1))
                profile_list.selection_clear(0, tk.END)
                profile_list.selection_set(select_idx)
                profile_list.see(select_idx)
            busy["selecting"] = False

        def fill(idx: int):
            if idx < 0 or idx >= len(profiles):
                return
            profile = profiles[idx]
            current["idx"] = idx
            name_var.set(str(profile.get("name") or ""))
            enabled_var.set("开启" if profile.get("enabled", True) else "关闭")
            chrome_var.set(str(profile.get("chrome_profile") or "Default"))
            youtube_channel_id_var.set(str(profile.get("youtube_channel_id") or ""))
            youtube_channel_name_var.set(str(profile.get("youtube_channel_name") or profile.get("name") or "未绑定"))
            flow_var.set(_normalize_profile_flow(str(profile.get("flow") or "simple")))
            visibility = str(profile.get("visibility") or "PRIVATE").upper()
            visibility_var.set(UPLOAD_VISIBILITY_LABELS.get(visibility, UPLOAD_VISIBILITY_LABELS["PRIVATE"]))
            title_var.set(str(profile.get("title_template") or ""))
            series_title_var.set(str(profile.get("series_title") or ""))
            series_format_var.set(str(profile.get("series_format") or "第{episode}话"))
            series_episode_var.set(str(profile.get("series_episode") or ""))
            series_total_var.set(str(profile.get("series_total") or ""))
            desc_text.delete("1.0", tk.END)
            desc_text.insert("1.0", str(profile.get("description") or ""))
            policy_var.set(str(profile.get("upload_policy") or "BTRA"))
            ad_interval_var.set(str(profile.get("ad_interval") or 60))
            ad_start_var.set(str(profile.get("ad_start") or 0))
            ad_text.configure(state=tk.NORMAL)
            ad_text.delete("1.0", tk.END)
            ad_text.insert("1.0", _upload_ad_template_to_text(profile.get("ad_suitability_template") or ""))
            mode_var.set(str(profile.get("publish_mode") or "immediate"))
            refresh_flow_ui()
            refresh_schedule_ui()

        def flush(idx: int) -> bool:
            if idx < 0 or idx >= len(profiles):
                return True
            try:
                profile = _normalize_upload_profile(
                    {
                        "name": name_var.get(),
                        "enabled": enabled_var.get() == "开启",
                        "chrome_profile": chrome_var.get(),
                        "youtube_channel_id": youtube_channel_id_var.get().strip(),
                        "youtube_channel_name": youtube_channel_name_var.get().strip(),
                        "flow": flow_var.get(),
                        "visibility": UPLOAD_VISIBILITY_VALUES.get(visibility_var.get(), "PRIVATE"),
                        "upload_policy": policy_var.get(),
                        "ad_interval": ad_interval_var.get(),
                        "ad_start": ad_start_var.get(),
                        "title_template": title_var.get(),
                        "series_title": series_title_var.get().strip(),
                        "series_format": series_format_var.get().strip() or "第{episode}话",
                        "series_episode": series_episode_var.get().strip(),
                        "series_total": series_total_var.get().strip(),
                        "description": desc_text.get("1.0", tk.END).strip(),
                        "ad_suitability_template": _upload_ad_template_from_text(ad_text.get("1.0", tk.END)),
                        "publish_mode": mode_var.get(),
                        "youtube_schedule_date": profiles[idx].get("youtube_schedule_date", ""),
                        "youtube_schedule_time": profiles[idx].get("youtube_schedule_time", "18:00"),
                        "youtube_schedule_timezone": profiles[idx].get("youtube_schedule_timezone", "Asia/Tokyo"),
                        "script_schedule_first_date": profiles[idx].get("script_schedule_first_date", ""),
                        "script_schedule_time": profiles[idx].get("script_schedule_time", "18:00"),
                        "script_schedule_interval_hours": profiles[idx].get("script_schedule_interval_hours", 24),
                        "script_schedule_timezone": profiles[idx].get("script_schedule_timezone", "Asia/Tokyo"),
                        "script_schedule_missed_action": profiles[idx].get("script_schedule_missed_action", "next_slot"),
                        "script_schedule_unfinished_action": profiles[idx].get("script_schedule_unfinished_action", "next_slot"),
                        "script_manual_queue": bool(profiles[idx].get("script_manual_queue", False)),
                    },
                    idx,
                )
            except Exception as exc:
                set_status(f"保存当前频道失败：{exc}", "red")
                return False
            profiles[idx] = profile
            return True

        def on_select(_event=None):
            if busy["selecting"]:
                return
            selection = profile_list.curselection()
            if not selection:
                return
            if not flush(current["idx"]):
                return
            idx = int(selection[0])
            fill(idx)
            rebuild(idx)

        def add_profile():
            if not flush(current["idx"]):
                return
            # A Google session belongs to the Chrome *profile*, not to a
            # channel-upload scheme.  New schemes used to get an invented
            # Account-N profile, which opened a blank Chrome and forced an
            # unnecessary Google login/verification even when the channel
            # lived under an account already signed in to the current profile.
            # Reuse the profile currently being edited; the operator can still
            # select or type a different Chrome profile when it is genuinely a
            # separate Google account.
            current_chrome_profile = str(chrome_var.get() or "").strip()
            if not current_chrome_profile:
                current_chrome_profile = str(
                    config.get("browser_chrome_profile", "Default") or "Default"
                ).strip() or "Default"
            profiles.append(
                _normalize_upload_profile(
                    {
                        "name": f"新频道{len(profiles) + 1}",
                        "enabled": True,
                        "chrome_profile": current_chrome_profile,
                        "flow": "simple",
                        "visibility": "PRIVATE",
                        "upload_policy": "BTRA",
                        "ad_interval": 60,
                        "ad_start": 0,
                    },
                    len(profiles),
                )
            )
            idx = len(profiles) - 1
            rebuild(idx)
            fill(idx)

        def delete_profile():
            selection = profile_list.curselection()
            if not selection:
                return
            if len(profiles) <= 1:
                set_status("至少保留一个频道方案。", "red")
                return
            idx = int(selection[0])
            profiles.pop(idx)
            idx = min(idx, len(profiles) - 1)
            rebuild(idx)
            fill(idx)

        def move_profile(delta: int):
            selection = profile_list.curselection()
            if not selection:
                return
            if not flush(current["idx"]):
                return
            idx = int(selection[0])
            new_idx = idx + delta
            if new_idx < 0 or new_idx >= len(profiles):
                return
            profiles[idx], profiles[new_idx] = profiles[new_idx], profiles[idx]
            rebuild(new_idx)
            fill(new_idx)

        def write_profiles_to_form(select_idx: int | None = None):
            if not flush(current["idx"]):
                return False
            if select_idx is None:
                selection = profile_list.curselection()
                select_idx = int(selection[0]) if selection else current["idx"]
            select_idx = max(0, min(select_idx or 0, len(profiles) - 1))
            selected = profiles[select_idx]
            names = [str(p.get("name") or "") for p in profiles]
            active_name = str(active_var.get() or "").strip()
            if active_name not in names:
                active_name = str(selected.get("name") or "")
                active_var.set(active_name)
            active_profile = next((p for p in profiles if str(p.get("name") or "") == active_name), selected)
            profiles_json = json.dumps(profiles, ensure_ascii=False)
            if "browser_profiles" in self.vars:
                self.vars["browser_profiles"].set(profiles_json)
            if "browser_active_profile" in self.vars:
                self.vars["browser_active_profile"].set(active_name)
            if "browser_chrome_profile" in self.vars:
                self.vars["browser_chrome_profile"].set(str(active_profile.get("chrome_profile") or "Default"))
            if "browser_flow" in self.vars:
                self.vars["browser_flow"].set(str(active_profile.get("flow") or "simple"))
            if "youtube_visibility" in self.vars:
                self.vars["youtube_visibility"].set(str(active_profile.get("visibility") or "PRIVATE"))
            if "browser_upload_policy" in self.vars:
                self.vars["browser_upload_policy"].set(str(active_profile.get("upload_policy") or "BTRA"))
            if "browser_ad_interval" in self.vars:
                self.vars["browser_ad_interval"].set(str(active_profile.get("ad_interval") or 60))
            if "browser_ad_start" in self.vars:
                self.vars["browser_ad_start"].set(str(active_profile.get("ad_start") or 0))
            if "youtube_title_template" in self.vars and str(active_profile.get("title_template") or "").strip():
                self.vars["youtube_title_template"].set(str(active_profile.get("title_template") or ""))
            if "youtube_description" in self.vars and str(active_profile.get("description") or "").strip():
                self.vars["youtube_description"].set(str(active_profile.get("description") or ""))
            if "browser_ad_suitability_template" in self.vars and active_profile.get("ad_suitability_template"):
                self.vars["browser_ad_suitability_template"].set(_upload_ad_template_to_text(active_profile.get("ad_suitability_template")))
            if "browser_upload_all_profiles" in self.vars:
                self.vars["browser_upload_all_profiles"].set(multi_var.get())
            def set_form_value(key: str, value: str):
                if key in self.vars:
                    self.vars[key].set(value)
                else:
                    self.vars[key] = tk.StringVar(value=value)

            publish_mode = str(active_profile.get("publish_mode") or "immediate")
            set_form_value("youtube_publish_mode", publish_mode)
            set_form_value("youtube_schedule_enabled", "开启" if publish_mode == "youtube" else "关闭")
            set_form_value("youtube_schedule_date", str(active_profile.get("youtube_schedule_date") or ""))
            set_form_value("youtube_schedule_time", str(active_profile.get("youtube_schedule_time") or "18:00"))
            set_form_value("youtube_schedule_timezone", str(active_profile.get("youtube_schedule_timezone") or "Asia/Tokyo"))
            set_form_value("script_schedule_first_date", str(active_profile.get("script_schedule_first_date") or ""))
            set_form_value("script_schedule_time", str(active_profile.get("script_schedule_time") or "18:00"))
            set_form_value("script_schedule_interval_hours", str(active_profile.get("script_schedule_interval_hours") or 24))
            set_form_value("script_schedule_timezone", str(active_profile.get("script_schedule_timezone") or "Asia/Tokyo"))
            set_form_value("script_schedule_missed_action", str(active_profile.get("script_schedule_missed_action") or "next_slot"))
            set_form_value("script_schedule_unfinished_action", str(active_profile.get("script_schedule_unfinished_action") or "next_slot"))
            if publish_mode in {"youtube", "script"} and "upload_enabled" in self.vars:
                self.vars["upload_enabled"].set("开启")
            widget = self.combo_widgets.get("browser_active_profile")
            if widget is not None:
                widget.configure(values=names)
            return True

        def open_youtube_batch_schedule():
            # Persist the editor first.  The shared scheduling dialog loads
            # its channel choices from the selected saved configuration.
            # Without this, an editor showing a renamed channel could still
            # open a dialog with its old saved name.
            if not write_profiles_to_form():
                return
            try:
                self._apply_config_form(save_profile=True)
            except Exception as exc:
                set_status(f"保存频道方案失败：{exc}", "red")
                return
            # Deliberately use the same entry point as the task-list context
            # menu, so these two places can never drift into different forms.
            self._schedule_selected_jobs_on_youtube()

        def open_script_batch_schedule():
            if not write_profiles_to_form():
                return
            try:
                self._apply_config_form(save_profile=True)
            except Exception as exc:
                set_status(f"保存频道方案失败：{exc}", "red")
                return
            self._schedule_selected_jobs_in_script()

        def save_and_close():
            if not write_profiles_to_form():
                return
            try:
                # The scheduler reads the selected configuration from
                # data/profiles.  Saving only the global settings file left
                # that configuration stale (for example "新频道3" while the
                # editor showed "世界線より配信中").
                self._apply_config_form(save_profile=True)
            except Exception as exc:
                set_status(f"写入配置失败：{exc}", "red")
                return
            set_status("已保存频道上传方案。", "green")
            win.destroy()

        def use_selected_only():
            selection = profile_list.curselection()
            if selection:
                active_var.set(str(profiles[int(selection[0])].get("name") or ""))
            multi_var.set("关闭")
            if write_profiles_to_form():
                try:
                    self._apply_config_form(save_profile=True)
                except Exception:
                    pass
                set_status(f"当前只上传：{active_var.get()}", "green")

        def enable_all_profiles():
            multi_var.set("开启")
            if write_profiles_to_form():
                try:
                    self._apply_config_form(save_profile=True)
                except Exception:
                    pass
                count = sum(1 for p in profiles if p.get("enabled", True))
                set_status(f"已开启顺序上传：{count} 个启用频道。", "green")

        def open_selected_profile():
            selection = profile_list.curselection()
            idx = int(selection[0]) if selection else current["idx"]
            if 0 <= idx < len(profiles):
                active_var.set(str(profiles[idx].get("name") or ""))
            if not write_profiles_to_form(idx):
                return
            profile = profiles[idx]
            chrome_profile = str(profile.get("chrome_profile") or "Default")
            channel_id = str(profile.get("youtube_channel_id") or "").strip()
            channel_name = str(profile.get("youtube_channel_name") or profile.get("name") or "").strip()
            set_status(f"正在打开 Chrome 资料：{chrome_profile}", "#9a5b00")

            def worker():
                try:
                    from app.vendor.stage5_upload_browser import _restart_chrome

                    def log(line):
                        self.root.after(0, lambda line=line: set_status(str(line), "#555"))

                    ok = _restart_chrome(config, log, chrome_profile)
                    if not ok:
                        self.root.after(0, lambda: set_status(f"打开失败：{chrome_profile}", "red"))
                        return
                    if channel_id:
                        from app.vendor.stage5_upload_browser import open_bound_studio_channel
                        if not open_bound_studio_channel(channel_id, channel_name, log):
                            self.root.after(0, lambda: set_status(
                                f"无法进入「{channel_name}」。请在新开的 Chrome 登录对应账号，再点此按钮。", "red"
                            ))
                            return
                        self.root.after(0, lambda: set_status(
                            f"已打开「{channel_name}」。上传前请核对 Studio 显示的频道。", "green"
                        ))
                        return
                    self.root.after(0, lambda: set_status(
                        "Chrome 已打开。此方案尚未绑定频道，请在 Studio 选好频道，再点“读取当前 Studio 并绑定”。",
                        "#9a5b00",
                    ))
                except Exception as exc:
                    self.root.after(0, lambda exc=exc: set_status(f"打开失败：{exc}", "red"))

            threading.Thread(target=worker, daemon=True).start()

        def bind_current_studio_channel():
            """Bind only after the operator has explicitly selected a Studio channel.

            A single Chrome profile can own several brand channels.  Reading it
            immediately after opening Studio silently captured the previously
            active channel and made separate upload schemes appear to share one
            binding.  Keep choosing and saving as two deliberate actions.
            """
            selection = profile_list.curselection()
            idx = int(selection[0]) if selection else current["idx"]
            if not (0 <= idx < len(profiles)):
                set_status("请先选择一个频道方案。", "red")
                return
            if not flush(current["idx"]):
                return
            scheme_name = str(profiles[idx].get("name") or "").strip()
            chrome_profile = str(profiles[idx].get("chrome_profile") or "Default").strip() or "Default"
            if not scheme_name:
                set_status("频道方案名称不能为空。", "red")
                return
            set_status("正在读取当前 Studio 频道…", "#9a5b00")

            def worker():
                try:
                    from app.vendor.stage5_upload_browser import read_current_studio_channel
                    identity = read_current_studio_channel(timeout_seconds=30)

                    def finish_binding():
                        target_idx = next(
                            (i for i, profile in enumerate(profiles)
                             if str(profile.get("name") or "").strip() == scheme_name),
                            None,
                        )
                        if target_idx is None:
                            set_status("频道方案已变化，请重新选择后绑定。", "red")
                            return
                        channel_id = str(identity.get("channel_id") or "").strip()
                        channel_name = str(identity.get("channel_name") or "").strip()
                        from app.youtube_channel_bindings import save_binding
                        save_binding(chrome_profile, scheme_name, channel_id, channel_name)
                        profiles[target_idx]["youtube_channel_id"] = channel_id
                        profiles[target_idx]["youtube_channel_name"] = channel_name
                        if current["idx"] == target_idx:
                            youtube_channel_id_var.set(channel_id)
                            youtube_channel_name_var.set(channel_name)
                        if not write_profiles_to_form(target_idx):
                            return
                        try:
                            self._apply_config_form(save_profile=True)
                        except Exception as exc:
                            set_status(f"绑定已读取但保存失败：{exc}", "red")
                            return
                        rebuild(target_idx)
                        set_status(f"已绑定：{channel_name}（{channel_id}）", "green")

                    self.root.after(0, finish_binding)
                except Exception as exc:
                    self.root.after(0, lambda exc=exc: set_status(f"读取当前频道失败：{exc}", "red"))

            threading.Thread(target=worker, daemon=True).start()

        ttk.Button(left_btns, text="新增频道", command=add_profile).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(left_btns, text="删除", command=delete_profile).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(left_btns, text="上移", command=lambda: move_profile(-1)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(left_btns, text="下移", command=lambda: move_profile(1)).pack(side=tk.LEFT)
        ttk.Button(action_box, text="打开 Chrome 并选择频道", command=open_selected_profile).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(action_box, text="读取当前 Studio 并绑定", command=bind_current_studio_channel).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(action_box, text="设为当前单频道上传", command=use_selected_only).pack(fill=tk.X, pady=(0, 4))
        ttk.Button(action_box, text="顺序上传全部启用频道", command=enable_all_profiles).pack(fill=tk.X)
        schedule_batch_btn.configure(command=open_youtube_batch_schedule)
        script_schedule_batch_btn.configure(command=open_script_batch_schedule)
        ttk.Button(form_btns, text="保存频道方案", style="Primary.TButton", command=save_and_close).pack(side=tk.RIGHT)
        ttk.Button(form_btns, text="关闭", command=win.destroy).pack(side=tk.RIGHT, padx=(0, 6))

        profile_list.bind("<<ListboxSelect>>", on_select)
        rebuild(0)
        fill(0)
        refresh_schedule_ui()
        try:
            win.bind("<Escape>", lambda _event: win.destroy())
            win.focus_set()
        except Exception:
            pass

    def _preview_subtitle(self):
        try:
            from PIL import Image, ImageDraw, ImageFont, ImageTk
        except Exception as exc:
            messagebox.showerror("无法预览", f"Pillow/ImageTk 不可用: {exc}")
            return

        width, height = 720, 405
        img = Image.new("RGB", (width, height), (28, 34, 44))
        draw = ImageDraw.Draw(img)
        for y in range(height):
            t = y / max(1, height - 1)
            color = (int(28 + 34 * t), int(34 + 25 * t), int(44 + 40 * t))
            draw.line((0, y, width, y), fill=color)
        draw.rectangle((0, int(height * 0.68), width, height), fill=(18, 18, 22))

        sample = "蒙头睡了十三个小时 醒来一看"
        font_size = max(16, int(int(float(self._ui_value("video_subtitle_size", "48"))) * width / max(1, int(config.get("video_width", 1080) or 1080))))
        font = self._preview_font(self._ui_value("video_subtitle_font", "Hiragino Mincho ProN"), font_size)
        max_chars = max(8, int(float(self._ui_value("video_subtitle_chars_per_line", "24"))))
        lines = self._wrap_preview_text(sample, max_chars)[: max(1, int(float(self._ui_value("video_subtitle_max_lines", "2"))))]
        text = "\n".join(lines)

        bbox = draw.multiline_textbbox((0, 0), text, font=font, spacing=8)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        margin = max(16, int(int(float(self._ui_value("video_subtitle_margin_v", "60"))) * height / max(1, int(config.get("video_height", 1920) or 1920))))
        pos = self._ui_value("video_subtitle_position", "下边")
        if "上" in pos:
            y = margin
        elif "中" in pos:
            y = (height - th) / 2
        else:
            y = height - margin - th
        x = (width - tw) / 2
        fill = self._rgb(self._ui_value("video_subtitle_color", "#FFFFFF"), (255, 255, 255))
        outline_fill = self._rgb(self._ui_value("video_subtitle_outline_color", "#000000"), (0, 0, 0))
        stroke = max(0, int(float(self._ui_value("video_subtitle_outline", "4")) * width / max(1, int(config.get("video_width", 1080) or 1080))))
        shadow = max(0, int(float(self._ui_value("video_subtitle_shadow", "1")) * width / max(1, int(config.get("video_width", 1080) or 1080))))
        if shadow:
            draw.multiline_text((x + shadow, y + shadow), text, font=font, fill=(0, 0, 0), spacing=8, align="center")
        draw.multiline_text((x, y), text, font=font, fill=fill, spacing=8, align="center", stroke_width=stroke, stroke_fill=outline_fill)

        win = tk.Toplevel(self.root)
        win.title("字幕样式预览")
        photo = ImageTk.PhotoImage(img)
        label = ttk.Label(win, image=photo)
        label.image = photo
        label.pack(padx=10, pady=10)

    def _preview_font(self, font_name: str, size: int):
        from PIL import ImageFont

        fonts_dir = Path(r"C:\Windows\Fonts")
        candidates: list[str | Path] = [font_name]
        if sys.platform == "darwin":
            mac_fonts = Path("/System/Library/Fonts")
            candidates.extend(sorted(mac_fonts.glob("*明朝*ProN*.ttc")))
            candidates.extend(
                [
                    mac_fonts / "ヒラギノ明朝 ProN.ttc",
                    mac_fonts / "PingFang.ttc",
                    Path("/Library/Fonts") / font_name,
                    Path.home() / "Library" / "Fonts" / font_name,
                ]
            )
        candidates.extend([
            fonts_dir / "msyhbd.ttc",
            fonts_dir / "msyh.ttc",
            fonts_dir / "simhei.ttf",
            fonts_dir / "NotoSansSC-VF.ttf",
            "msyhbd.ttc",
            "msyh.ttc",
            "simhei.ttf",
        ])
        for candidate in candidates:
            try:
                return ImageFont.truetype(str(candidate), size)
            except Exception:
                continue
        return ImageFont.load_default()

    @staticmethod
    def _rgb(value: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
        text = str(value or "").strip().lstrip("#")
        if len(text) == 3:
            text = "".join(ch * 2 for ch in text)
        if len(text) != 6:
            return fallback
        try:
            return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
        except ValueError:
            return fallback

    @staticmethod
    def _wrap_preview_text(text: str, chars_per_line: int) -> list[str]:
        rows: list[str] = []
        current = ""
        for ch in text:
            current += ch
            if len(current) >= chars_per_line:
                rows.append(current)
                current = ""
        if current:
            rows.append(current)
        return rows or [text]

    def _search_books(self):
        keyword = self.search_var.get().strip()
        if not keyword:
            return
        self._search_seq += 1
        seq = self._search_seq
        self.search_tree.delete(*self.search_tree.get_children())
        self.search_tree.insert("", tk.END, values=("搜索中...", "", "", "", "", "", ""))
        mode = self.source_mode_var.get()
        self.search_button.configure(state=tk.DISABLED)

        def worker():
            try:
                items = pr.search_books(keyword, site="source_catalog", source=mode, media="小说", limit=20, enrich_latest=False)
                rows = [
                    (x.title, x.author, x.source, x.content_type, x.paid_label, x.latest_chapter, x.ref)
                    for x in items
                ]
                if not rows:
                    rows = [("没有搜索结果或站点超时", "", "", "", "", "", "")]
            except Exception as exc:
                rows = [(f"搜索失败: {exc}", "", "", "", "", "", "")]
            self._search_result_queue.put((seq, rows))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(100, self._poll_search_results)

    def _poll_search_results(self):
        handled = False
        while True:
            try:
                seq, rows = self._search_result_queue.get_nowait()
            except queue.Empty:
                break
            handled = True
            self._finish_search(seq, rows)
        if not handled and str(self.search_button.cget("state")) == tk.DISABLED:
            self.root.after(100, self._poll_search_results)

    def _finish_search(self, seq: int, rows):
        if seq != self._search_seq:
            return
        self._render_search(rows)
        self.search_button.configure(state=tk.NORMAL)

    def _render_search(self, rows):
        self.search_tree.delete(*self.search_tree.get_children())
        self._search_refs.clear()
        for row in rows:
            iid = self.search_tree.insert("", tk.END, values=row)
            self._search_refs[iid] = row[-1]

    def _add_selected_search(self):
        for iid in self.search_tree.selection():
            ref = self._search_refs.get(iid, "")
            values = self.search_tree.item(iid, "values")
            if ref:
                self._create_queued_job(str(values[0] or "book"), ref)

    def _add_selected_search_to_longform(self):
        selected = list(self.search_tree.selection())
        if len(selected) != 1:
            messagebox.showwarning("请选择一本书", "长篇项目一次只能绑定一本书。")
            return
        iid = selected[0]
        ref = self._search_refs.get(iid, "")
        values = self.search_tree.item(iid, "values")
        title = str(values[0] or "长篇小说").strip()
        if not ref:
            messagebox.showwarning("书源无效", "这本书缺少可抓取的引用。")
            return
        project_name = simpledialog.askstring("加入长篇项目", "项目名称：", initialvalue=title, parent=self.root)
        if not project_name or not project_name.strip():
            return
        try:
            project = pr.create_novel_project(project_name.strip())
            pr.bind_novel_project_longform_source(
                str(project["project_id"]), kind="book", reference=ref, title=title,
            )
        except Exception as exc:
            messagebox.showerror("创建长篇项目失败", str(exc))
            return
        self._source_notebook.select(self._source_project_tab)
        self._rebuild_project_tree()
        project_id = str(project["project_id"])
        iid = next((key for key, value in self._project_tree_ids.items() if value == project_id), "")
        if iid:
            self.project_tree.selection_set(iid)
            self.project_tree.see(iid)
        self._load_current_project_series_settings()

    def _add_manual_text(self):
        text = self.manual_text.get("1.0", tk.END).strip()
        if not text:
            messagebox.showwarning("没有文本", "请先粘贴文章正文。")
            return
        title = self.manual_title.get().strip() or next((x.strip() for x in text.splitlines() if x.strip()), "article")
        path = _save_import_text(title, text)
        self._create_queued_job(title, str(path))
        self.manual_text.delete("1.0", tk.END)

    def _choose_imported_mp3(self) -> str:
        path = filedialog.askopenfilename(
            title="选择已生成的完整配音 MP3",
            filetypes=[("MP3 audio", "*.mp3"), ("All files", "*.*")],
        )
        if not path:
            return ""
        try:
            pr.inspect_imported_audio(path)
        except Exception as exc:
            messagebox.showerror("MP3 无效", str(exc))
            return ""
        return path

    def _add_manual_text_with_audio(self):
        text = self.manual_text.get("1.0", tk.END).strip()
        if not text:
            messagebox.showwarning("没有文本", "请先粘贴用来生成这份 MP3 的原文。")
            return
        audio_path = self._choose_imported_mp3()
        if not audio_path:
            return
        title = self.manual_title.get().strip() or next((x.strip() for x in text.splitlines() if x.strip()), "article")
        path = _save_import_text(title, text)
        job_id = self._create_queued_job(title, str(path), imported_audio_path=audio_path)
        if job_id:
            self.manual_text.delete("1.0", tk.END)
            messagebox.showinfo(
                "正文 + MP3 已加入",
                "任务已设为跳过 TTS。\n字幕时间会按原文长度估算，视频总时长与 MP3 一致。",
            )

    def _create_jobs_from_preliminary_packages(self, packages: list[dict]) -> tuple[int, list[str]]:
        """Create fresh imported-audio jobs from validated preliminary packages."""
        created = 0
        errors: list[str] = []
        for package in packages:
            try:
                job_id = self._create_queued_job(
                    str(package["title"]),
                    str(package["text_path"]),
                    imported_audio_path=str(package["audio_path"]),
                )
                if not job_id:
                    continue
                try:
                    job_dir = pr.job_dir_for(job_id)
                    for name, source in dict(package.get("reusable_json") or {}).items():
                        shutil.copy2(Path(source), job_dir / name)
                    if package.get("reusable_json"):
                        pr.append_log(
                            job_dir,
                            "preliminary package: restored reusable text/story/character JSON; "
                            "titles, image prompts, images and video will regenerate",
                        )
                except Exception:
                    try:
                        pr.delete_job(job_id)
                    except Exception:
                        pass
                    raise
                created += 1
            except Exception as exc:
                package_dir = Path(package.get("package_dir") or "预备分包")
                errors.append(f"{package_dir.name}: {exc}")
        return created, errors

    def _import_files_or_folders(self):
        """Choose files/folders once, then recursively classify everything."""
        try:
            selected = _choose_import_files_and_folders()
        finally:
            if sys.platform == "darwin":
                self.root.after(100, self.root.focus_force)
        if not selected:
            return
        try:
            preliminary_packages, selected = _split_preliminary_package_imports(selected)
        except Exception as exc:
            messagebox.showerror("预备分包无法导入", str(exc))
            return
        preliminary_created, preliminary_errors = self._create_jobs_from_preliminary_packages(preliminary_packages)
        if preliminary_errors:
            messagebox.showerror("预备分包未完全导入", "\n".join(preliminary_errors))
        if not selected:
            if preliminary_created:
                messagebox.showinfo(
                    "预备分包已导入",
                    f"已新建 {preliminary_created} 个任务。开始任务后会调用图片 API 重新生图并合成正片。",
                )
            return
        explicit_files = [path for path in selected if path.is_file()]
        folders, _nested_count = _remove_nested_import_folders(
            [path for path in selected if path.is_dir()]
        )
        discovered = list(explicit_files)
        for folder in folders:
            discovered.extend(
                path for path in folder.rglob("*")
                if path.is_file()
                and path.suffix.lower() in {".txt", ".mp3"}
                and path.name != ".novel_video_series_bible.json"
            )
        discovered = list(dict.fromkeys(path.resolve(strict=False) for path in discovered))
        if not discovered:
            messagebox.showwarning(
                "没有可导入文件",
                "所选内容中没有找到正文 TXT、MP3 或读音词典。",
            )
            return
        self._import_files(discovered, pair_within_parent=True)

    def _add_txt_to_longform(self):
        path = filedialog.askopenfilename(
            title="选择要作为长篇来源的 TXT",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not path:
            return
        source = Path(path).expanduser()
        if not source.is_file() or source.suffix.lower() != ".txt":
            messagebox.showwarning("文件无效", "请选择一份 TXT 正文。")
            return
        project_name = simpledialog.askstring("加入长篇项目", "项目名称：", initialvalue=source.stem, parent=self.root)
        if not project_name or not project_name.strip():
            return
        try:
            project = pr.create_novel_project(project_name.strip())
            pr.bind_novel_project_longform_source(
                str(project["project_id"]), kind="txt", reference=str(source.resolve()), title=source.stem,
            )
        except Exception as exc:
            messagebox.showerror("创建长篇项目失败", str(exc))
            return
        self._source_notebook.select(self._source_project_tab)
        self._rebuild_project_tree()

    def _import_files(
        self,
        selected_paths: list[str | Path] | tuple[str | Path, ...] | None = None,
        *,
        pair_within_parent: bool = False,
        forced_project_id: str = "",
    ):
        """Import all related files in one selection, pairing them by filename."""
        selected = selected_paths
        if selected is None:
            selected = filedialog.askopenfilenames(
                title="选择正文 TXT、可选同名 MP3 和可选同名读音词典",
                filetypes=[("Supported files", ("*.txt", "*.mp3")), ("All files", "*.*")],
            )
        if not selected:
            return
        matched = _match_import_files(list(selected), pair_within_parent=pair_within_parent)
        if not matched["pairs"]:
            messagebox.showwarning("没有正文", "请选择至少一个正文 TXT。词典 TXT 需要与正文一起选择。")
            return
        text_paths = [
            text_path for text_path, _audio_path, _dictionary_path in matched["pairs"]
        ]
        project_assignments = (
            self._project_assignments_for_forced_import(forced_project_id, text_paths)
            if forced_project_id
            else self._confirm_import_projects(text_paths)
        )
        if project_assignments is None:
            return

        invalid_audio: list[tuple[Path, str]] = []
        invalid_dictionary: list[tuple[Path, str]] = []
        created = 0
        audio_attached = 0
        dictionary_attached = 0
        project_attached = 0
        for text_path, audio_path, dictionary_path in matched["pairs"]:
            if audio_path:
                try:
                    pr.inspect_imported_audio(audio_path)
                except Exception as exc:
                    invalid_audio.append((audio_path, str(exc)))
                    audio_path = None
            if dictionary_path:
                try:
                    if self._inspect_pronunciation_dictionary_with_choices(dictionary_path) is None:
                        dictionary_path = None
                except Exception as exc:
                    invalid_dictionary.append((dictionary_path, str(exc)))
                    dictionary_path = None
            project_choice = project_assignments.get(str(text_path.resolve(strict=False)), {})
            job_id = self._create_queued_job(
                text_path.stem,
                str(text_path),
                dictionary_path=str(dictionary_path) if dictionary_path else "",
                imported_audio_path=str(audio_path) if audio_path else None,
                project_id=str(project_choice.get("project_id") or ""),
                project_episode=int(project_choice.get("episode") or 0),
            )
            if job_id:
                created += 1
                audio_attached += int(audio_path is not None)
                dictionary_attached += int(dictionary_path is not None)
                project_attached += int(bool(project_choice))

        report = [
            f"已创建 {created} 个任务，其中 {project_attached} 个已归入小说项目，"
            f"{audio_attached} 个自动跳过 TTS，{dictionary_attached} 个自动附加读音词典。"
        ]
        if matched["ambiguous"]:
            report.append("以下文件名匹配到多个候选文件，未导入：\n" + "\n".join(
                f"  - {text.name} 的 {kind}：{', '.join(path.name for path in candidates)}"
                for text, kind, candidates in matched["ambiguous"]
            ))
        if matched["unused_audio"]:
            report.append("未找到同名正文的 MP3（未使用）：\n" + "\n".join(f"  - {path.name}" for path in matched["unused_audio"]))
        if matched["unused_dictionaries"]:
            report.append("未找到同名正文的词典（未使用）：\n" + "\n".join(f"  - {path.name}" for path in matched["unused_dictionaries"]))
        if invalid_audio:
            report.append("无效 MP3，已作为普通 TTS 任务导入：\n" + "\n".join(f"  - {path.name}: {error}" for path, error in invalid_audio))
        if invalid_dictionary:
            report.append("无效词典，未附加：\n" + "\n".join(f"  - {path.name}: {error}" for path, error in invalid_dictionary))
        if matched["unsupported"]:
            report.append("不支持的文件：\n" + "\n".join(f"  - {path.name}" for path in matched["unsupported"]))
        report.append("配对规则：同一作品名的正文、MP3、词典自动组合；例如《作品.txt》《作品.mp3》《作品_读音词典.txt》。")
        if len(report) == 2:
            messagebox.showinfo("文件导入完成", "\n\n".join(report))
        else:
            messagebox.showwarning("文件导入完成", "\n\n".join(report))

    def _confirm_import_projects(self, text_paths: list[Path]) -> dict[str, dict] | None:
        """Ask once per detected series before any task is created."""
        groups = pr.detect_import_project_groups(text_paths)
        assignments: dict[str, dict] = {}
        for group in groups:
            paths = [Path(path) for path in group.get("paths") or []]
            existing = group.get("existing_project")
            preview = "\n".join(f"  • {path.name}" for path in paths[:8])
            if len(paths) > 8:
                preview += f"\n  • ……另有 {len(paths) - 8} 个文件"
            reason = str(group.get("reason") or "文件名称和目录匹配")
            if isinstance(existing, dict) and existing.get("project_id"):
                prompt = (
                    f"检测到这些正文可能属于已有项目《{existing.get('name')}》。\n"
                    f"判断依据：{reason}\n\n{preview}\n\n"
                    "选择“是”：加入该项目并共享人物分析、人名关系和人设图。\n"
                    "选择“否”：作为独立任务导入。\n"
                    "选择“取消”：取消整次导入。"
                )
                project = existing
            else:
                prompt = (
                    f"检测到 {len(paths)} 个正文可能属于同一系列《{group.get('name')}》。\n"
                    f"判断依据：{reason}\n\n{preview}\n\n"
                    "选择“是”：创建小说项目并共享人物分析、人名关系和人设图。\n"
                    "选择“否”：作为独立任务导入。\n"
                    "选择“取消”：取消整次导入。"
                )
                project = None
            answer = messagebox.askyesnocancel(
                "检测到小说项目",
                prompt,
                icon=messagebox.QUESTION,
            )
            if answer is None:
                return None
            if not answer:
                continue
            if project is None:
                project = pr.create_novel_project(
                    str(group.get("name") or "未命名项目"),
                    aliases=[path.stem for path in paths],
                    source_directories={str(path.parent) for path in paths},
                    series_video_settings={
                        "shared_novel_title": str(group.get("name") or "未命名项目"),
                        "shared_novel_title_locked": False,
                    },
                )
            episodes = group.get("episodes") if isinstance(group.get("episodes"), dict) else {}
            for path in paths:
                assignments[str(path.resolve(strict=False))] = {
                    "project_id": str(project.get("project_id") or ""),
                    "episode": int(episodes.get(str(path), 0) or 0),
                }
        return assignments

    def _project_assignments_for_forced_import(
        self,
        project_id: str,
        text_paths: list[Path],
    ) -> dict[str, dict]:
        project = pr.load_novel_project(project_id)
        if not project:
            raise FileNotFoundError(f"小说项目不存在：{project_id}")
        settings = project.get("series_video_settings") or {}
        try:
            next_episode = max(1, int(settings.get("episode_start") or 1))
        except (TypeError, ValueError):
            next_episode = 1
        used = set()
        for job_id in project.get("jobs") or []:
            status = pr.load_status(str(job_id), include_worker=False)
            try:
                episode = int(status.get("project_episode") or 0)
            except (TypeError, ValueError):
                episode = 0
            if episode > 0:
                used.add(episode)
        assignments: dict[str, dict] = {}
        ordered = sorted(
            text_paths,
            key=lambda path: self._natural_task_key(path.name),
        )
        for path in ordered:
            episode = pr.infer_project_episode(path)
            if episode <= 0 or episode in used:
                while next_episode in used:
                    next_episode += 1
                episode = next_episode
                next_episode += 1
            used.add(episode)
            assignments[str(path.resolve(strict=False))] = {
                "project_id": project_id,
                "episode": episode,
            }
        return assignments

    def _import_folder(self):
        """Recursively import selected novel folders after an explicit confirmation."""
        selected, nested_count = _remove_nested_import_folders(_choose_import_folders())
        if not selected:
            return
        try:
            preliminary_packages, selected = _split_preliminary_package_imports(selected)
        except Exception as exc:
            messagebox.showerror("预备分包无法导入", str(exc))
            return
        preliminary_created, preliminary_errors = self._create_jobs_from_preliminary_packages(preliminary_packages)
        if preliminary_errors:
            messagebox.showerror("预备分包未完全导入", "\n".join(preliminary_errors))
        if not selected:
            if preliminary_created:
                messagebox.showinfo(
                    "预备分包已导入",
                    f"已新建 {preliminary_created} 个任务。开始任务后会调用图片 API 重新生图并合成正片。",
                )
            return

        imports: list[tuple[Path, dict]] = []
        total_files = 0
        total_tasks = 0
        for root in selected:
            files = [
                str(path) for path in root.rglob("*")
                if path.is_file()
                and path.suffix.lower() in {".txt", ".mp3"}
                and path.name != ".novel_video_series_bible.json"
            ]
            matched = _match_import_files(files)
            imports.append((root, matched))
            total_files += len(files)
            total_tasks += len(matched["pairs"])

        if not total_files or not total_tasks:
            messagebox.showwarning(
                "没有可导入正文",
                f"所选 {len(selected)} 个文件夹及其子文件夹中没有可导入的正文 TXT。",
            )
            return

        folder_preview = "\n".join(f"  • {root.name or str(root)}" for root in selected[:8])
        if len(selected) > 8:
            folder_preview += f"\n  • ……另有 {len(selected) - 8} 个文件夹"
        nested_note = (
            f"\n\n为避免重复导入，已忽略 {nested_count} 个同时选中的下级文件夹。"
            if nested_count else ""
        )
        confirmed = messagebox.askyesno(
            "确认文件夹导入",
            f"确认导入 {len(selected)} 个文件夹吗？\n\n"
            f"扫描到 {total_files} 个 TXT/MP3 文件，将创建 {total_tasks} 个正文任务。\n\n"
            f"所选文件夹：\n{folder_preview}{nested_note}",
            icon=messagebox.WARNING,
            default=messagebox.NO,
        )
        if not confirmed:
            return

        all_text_paths = [
            text_path
            for _root, matched in imports
            for text_path, _audio_path, _dictionary_path in matched["pairs"]
        ]
        project_assignments = self._confirm_import_projects(all_text_paths)
        if project_assignments is None:
            return

        created = 0
        project_attached = 0
        for _root, matched in imports:
            for text_path, audio_path, dictionary_path in matched["pairs"]:
                project_choice = project_assignments.get(str(text_path.resolve(strict=False)), {})
                job_id = self._create_queued_job(
                    text_path.stem,
                    str(text_path),
                    dictionary_path=str(dictionary_path) if dictionary_path else "",
                    imported_audio_path=str(audio_path) if audio_path else None,
                    project_id=str(project_choice.get("project_id") or ""),
                    project_episode=int(project_choice.get("episode") or 0),
                )
                created += int(bool(job_id))
                project_attached += int(bool(job_id and project_choice))
        messagebox.showinfo(
            "文件夹导入完成",
            f"已从 {len(selected)} 个文件夹导入 {created} 个正文任务，"
            f"其中 {project_attached} 个已归入小说项目。\n"
            "项目内任务会共享人物分析、人名关系和人设图。",
        )

    def _import_text_audio_pair(self):
        selected = filedialog.askopenfilenames(
            title="同时选中 1 份原文 TXT 和 1 份完整配音 MP3",
            filetypes=[("TXT and MP3", ("*.txt", "*.mp3")), ("All files", "*.*")],
        )
        if not selected:
            return
        text_files = [Path(path) for path in selected if Path(path).suffix.lower() == ".txt"]
        audio_files = [Path(path) for path in selected if Path(path).suffix.lower() == ".mp3"]
        unsupported = [Path(path).name for path in selected if Path(path).suffix.lower() not in {".txt", ".mp3"}]
        if len(text_files) != 1 or len(audio_files) != 1 or unsupported:
            details = []
            if len(text_files) != 1:
                details.append(f"TXT 已选 {len(text_files)} 份")
            if len(audio_files) != 1:
                details.append(f"MP3 已选 {len(audio_files)} 份")
            if unsupported:
                details.append("不支持的文件：" + "、".join(unsupported))
            messagebox.showwarning(
                "请选择一对文件",
                "请在同一个窗口中同时选中 1 份 TXT 和 1 份 MP3。\n"
                + "\n".join(details),
            )
            return
        text_path = text_files[0]
        audio_path = audio_files[0]
        try:
            pr.inspect_imported_audio(audio_path)
        except Exception as exc:
            messagebox.showerror("MP3 无效", str(exc))
            return
        title = Path(text_path).stem
        job_id = self._create_queued_job(title, str(text_path), imported_audio_path=str(audio_path))
        if job_id:
            messagebox.showinfo(
                "正文 + MP3 已加入",
                f"已导入：\n正文：{Path(text_path).name}\n音频：{Path(audio_path).name}\n\n"
                "该任务会跳过 TTS，直接继续画面、字幕、封面和视频流程。",
            )

    def _import_txt_files(self):
        files = filedialog.askopenfilenames(
            title="选择正文和读音词典 TXT（可混合多选）",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not files:
            return
        initial = _match_batch_texts_and_dictionaries(list(files))
        if not initial["dictionaries"]:
            project_assignments = self._confirm_import_projects(list(initial["texts"]))
            if project_assignments is None:
                return
            for text_path in initial["texts"]:
                project_choice = project_assignments.get(str(text_path.resolve(strict=False)), {})
                self._create_queued_job(
                    text_path.stem,
                    str(text_path),
                    project_id=str(project_choice.get("project_id") or ""),
                    project_episode=int(project_choice.get("episode") or 0),
                )
            return

        valid_dictionaries: list[Path] = []
        invalid_dictionaries: list[tuple[Path, str]] = []
        for dictionary_path in initial["dictionaries"]:
            try:
                if self._inspect_pronunciation_dictionary_with_choices(dictionary_path) is not None:
                    valid_dictionaries.append(dictionary_path)
            except Exception as exc:
                invalid_dictionaries.append((dictionary_path, str(exc)))

        matched = _match_batch_texts_and_dictionaries([*initial["texts"], *valid_dictionaries])
        project_assignments = self._confirm_import_projects(list(initial["texts"]))
        if project_assignments is None:
            return
        created_with_dictionary = 0
        for text_path, dictionary_path in matched["pairs"]:
            project_choice = project_assignments.get(str(text_path.resolve(strict=False)), {})
            self._create_queued_job(
                text_path.stem,
                str(text_path),
                dictionary_path=str(dictionary_path),
                project_id=str(project_choice.get("project_id") or ""),
                project_episode=int(project_choice.get("episode") or 0),
            )
            created_with_dictionary += 1

        texts_without_dictionary = [
            *matched["unmatched_texts"],
            *(text_path for text_path, _candidates in matched["ambiguous_texts"]),
        ]
        for text_path in texts_without_dictionary:
            # An explicit empty value prevents a previously selected global
            # dictionary from being attached to the wrong batch item.
            project_choice = project_assignments.get(str(text_path.resolve(strict=False)), {})
            self._create_queued_job(
                text_path.stem,
                str(text_path),
                dictionary_path="",
                project_id=str(project_choice.get("project_id") or ""),
                project_episode=int(project_choice.get("episode") or 0),
            )

        report = [
            f"成功创建 {created_with_dictionary + len(texts_without_dictionary)} 个正文任务："
            f"{created_with_dictionary} 个已自动附加词典，"
            f"{len(texts_without_dictionary)} 个按普通方式导入。"
        ]
        if matched["unmatched_texts"]:
            names = "\n".join(f"  - {path.name}" for path in matched["unmatched_texts"])
            report.append(f"未找到同名词典，已按普通正文导入：\n{names}")
        if matched["ambiguous_texts"]:
            rows = []
            for text_path, candidates in matched["ambiguous_texts"]:
                rows.append(f"  - {text_path.name} → {', '.join(path.name for path in candidates)}")
            report.append("找到多个同名词典，无法安全选择；正文已按普通方式导入：\n" + "\n".join(rows))
        if matched["unused_dictionaries"]:
            names = "\n".join(f"  - {path.name}" for path in matched["unused_dictionaries"])
            report.append(f"没有对应正文、未使用的词典：\n{names}")
        if invalid_dictionaries:
            names = "\n".join(f"  - {path.name}: {error}" for path, error in invalid_dictionaries)
            report.append(f"格式无效的词典：\n{names}")
        report.append("推荐命名：作品名_正文.txt + 作品名_读音词典.txt")
        message = "\n\n".join(report)
        if created_with_dictionary + len(texts_without_dictionary) and not any(
            (matched["unmatched_texts"], matched["ambiguous_texts"], matched["unused_dictionaries"], invalid_dictionaries)
        ):
            messagebox.showinfo("批量配对完成", message)
        else:
            messagebox.showwarning("批量配对结果", message)

    def _choose_pronunciation_dictionary(self) -> str:
        path = filedialog.askopenfilename(
            title="选择日语读音词典",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not path:
            return ""
        try:
            resolved = self._inspect_pronunciation_dictionary_with_choices(path)
            if resolved is None:
                return ""
            info, _choices = resolved
        except Exception as exc:
            messagebox.showerror("读音词典无效", str(exc))
            return ""
        self.pronunciation_dictionary_var.set(str(info["path"]))
        selected_ids = self._selected_job_ids()
        if selected_ids:
            self._attach_pronunciation_dictionary_to_jobs(selected_ids, str(info["path"]))
        else:
            messagebox.showinfo("读音词典已选择", f"已识别 {info['entries']} 条读音。之后新建的任务会自动附加此词典。")
        return str(info["path"])

    def _choose_pronunciation_conflicts(self, conflicts: list[dict]) -> dict[str, str] | None:
        """Show all duplicate dictionary readings and return the user's choices."""
        win = tk.Toplevel(self.root)
        win.title("选择本任务使用的读音")
        win.geometry("620x520")
        win.minsize(500, 360)
        win.transient(self.root)
        win.grab_set()

        outer = ttk.Frame(win, padding=14)
        outer.pack(fill=tk.BOTH, expand=True)
        ttk.Label(
            outer,
            text="词典里以下词语有多个读音。请为本任务各选一个，不会修改原始 TXT。",
            wraplength=570,
        ).pack(anchor=tk.W, pady=(0, 10))

        body = ttk.Frame(outer)
        body.pack(fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(body, highlightthickness=0)
        scrollbar = ttk.Scrollbar(body, orient=tk.VERTICAL, command=canvas.yview)
        rows = ttk.Frame(canvas)
        rows.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        window_id = canvas.create_window((0, 0), window=rows, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(window_id, width=e.width))
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        variables: dict[str, tk.StringVar] = {}
        for item in conflicts:
            written = str(item["written"])
            readings = [str(value) for value in item["readings"]]
            box = ttk.LabelFrame(rows, text=f"{written}（词典第 {', '.join(map(str, item.get('lines', [])))} 行）", padding=8)
            box.pack(fill=tk.X, pady=(0, 8))
            variable = tk.StringVar(value=readings[0])
            variables[written] = variable
            for reading in readings:
                ttk.Radiobutton(box, text=reading, value=reading, variable=variable).pack(anchor=tk.W, pady=2)

        result: dict[str, str] | None = None

        def confirm():
            nonlocal result
            result = {written: variable.get() for written, variable in variables.items()}
            win.destroy()

        buttons = ttk.Frame(outer)
        buttons.pack(fill=tk.X, pady=(10, 0))
        ttk.Button(buttons, text="取消", command=win.destroy).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="使用所选读音", style="Primary.TButton", command=confirm).pack(side=tk.RIGHT, padx=(0, 8))
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.bind("<Escape>", lambda _event: win.destroy())
        win.bind("<Return>", lambda _event: confirm())
        win.wait_visibility()
        win.focus_force()
        self.root.wait_window(win)
        return result

    def _inspect_pronunciation_dictionary_with_choices(self, path: str | Path):
        cache_key = str(Path(path).expanduser().resolve())
        choices = dict(self._pronunciation_resolution_cache.get(cache_key, {}))
        try:
            info = pr.inspect_pronunciation_dictionary(path, conflict_choices=choices or None)
        except pr.PronunciationDictionaryConflictError as exc:
            selected = self._choose_pronunciation_conflicts(exc.conflicts)
            if selected is None:
                return None
            choices.update(selected)
            info = pr.inspect_pronunciation_dictionary(path, conflict_choices=choices)
        self._pronunciation_resolution_cache[cache_key] = choices
        return info, choices

    def _attach_pronunciation_dictionary_with_choices(self, job_id: str, path: str):
        resolved = self._inspect_pronunciation_dictionary_with_choices(path)
        if resolved is None:
            return None
        _info, choices = resolved
        return pr.attach_pronunciation_dictionary(job_id, path, conflict_choices=choices or None)

    def _clear_pronunciation_dictionary(self):
        self.pronunciation_dictionary_var.set("")

    def _attach_pronunciation_dictionary_to_selected(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在任务队列中选择任务。")
            return
        path = self.pronunciation_dictionary_var.get().strip()
        if not path:
            self._choose_pronunciation_dictionary()
            return
        self._attach_pronunciation_dictionary_to_jobs(ids, path)

    def _attach_pronunciation_dictionary_to_jobs(self, ids: list[str], path: str):
        errors = []
        attached = 0
        reset_segments = 0
        for job_id in ids:
            try:
                result = self._attach_pronunciation_dictionary_with_choices(job_id, path)
                if result is None:
                    break
                attached += 1
                reset_segments += int(result.get("reset_segments", 0))
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        if errors:
            messagebox.showerror("附加读音词典失败", "\n".join(errors))
        if attached:
            messagebox.showinfo(
                "读音词典已附加",
                f"已附加到 {attached} 个任务；已重置 {reset_segments} 个旧 TTS 段。启动任务后会按新读音重新配音。",
            )

    def _refresh_profile_pronunciation_dictionary_status(self):
        variable = getattr(self, "_profile_pronunciation_dictionary_status", None)
        if variable is None:
            return
        try:
            profile = str(getattr(self, "profile_var", tk.StringVar(value=config.get("active_profile", "配置1"))).get() or config.get("active_profile", "配置1"))
            info = pr.profile_pronunciation_dictionary_info(profile)
            scope_name = "共用词库" if info.get("scope") == "shared" else f"配置「{info['profile']}」独立词库"
            variable.set(f"{scope_name}：{info['entries']} 条 ｜ {Path(info['path']).name}")
        except Exception as exc:
            variable.set(f"配置词库状态读取失败：{redact_secret_text(exc)}")

    def _edit_profile_pronunciation_dictionary(self):
        profile = str(getattr(self, "profile_var", tk.StringVar(value=config.get("active_profile", "配置1"))).get() or "配置1").strip() or "配置1"
        path = pr.profile_pronunciation_dictionary_info(profile)["path"]
        source = Path(path).read_text(encoding="utf-8-sig") if Path(path).exists() else ""
        dialog = tk.Toplevel(self.root)
        scope_name = "共用词库" if config.get("tts_pronunciation_dictionary_scope", "profile") == "shared" else f"配置「{profile}」独立词库"
        dialog.title(f"编辑{scope_name}")
        dialog.geometry("760x620")
        dialog.transient(self.root)
        outer = ttk.Frame(dialog, padding=14)
        outer.pack(fill=tk.BOTH, expand=True)
        ttk.Label(outer, text="一行一个：原文词语=ひらがなのよみ。完整短语优先，例如：字は=あざなは。", wraplength=700).pack(anchor=tk.W, pady=(0, 8))
        editor = scrolledtext.ScrolledText(outer, wrap=tk.WORD, font=(MONO_FONT, UI_SMALL_FONT_SIZE))
        editor.pack(fill=tk.BOTH, expand=True)
        editor.insert("1.0", source)

        def save():
            content = editor.get("1.0", tk.END).strip()
            try:
                entries = pr.parse_pronunciation_dictionary(content)
            except Exception as exc:
                messagebox.showerror("词库格式无效", str(exc), parent=dialog)
                return
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text("\n".join(f"{written}={reading}" for written, reading in entries) + "\n", encoding="utf-8")
            self._refresh_profile_pronunciation_dictionary_status()
            dialog.destroy()

        buttons = ttk.Frame(outer)
        buttons.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(buttons, text="取消", command=dialog.destroy).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="保存词库", style="Primary.TButton", command=save).pack(side=tk.RIGHT, padx=(0, 8))

    def _import_tasks_into_profile_pronunciation_dictionary(self):
        profile = str(getattr(self, "profile_var", tk.StringVar(value=config.get("active_profile", "配置1"))).get() or "配置1").strip() or "配置1"
        try:
            result = pr.import_task_pronunciation_dictionaries_to_profile(profile)
        except Exception as exc:
            messagebox.showerror("汇总配置词库失败", redact_secret_text(exc))
            return
        self._refresh_profile_pronunciation_dictionary_status()
        messagebox.showinfo(
            "读音词库已汇总",
            f"已扫描配置「{result['profile']}」的 {result['jobs_seen']} 个任务、{result['source_files']} 份词典；\n"
            f"新增 {result['added']} 条，当前共 {result['entries']} 条。\n"
            f"已移除 {result.get('pruned_single_character', 0)} 条单字词，"
            f"{len(result['conflicts'])} 条同词异读未自动覆盖。",
        )

    def _generate_pronunciation_dictionary_for_selected(self):
        """Create a double-audited TTS-only dictionary for already-made jobs."""
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在任务队列中选择任务。")
            return
        if not messagebox.askyesno(
            "AI 生成读音词典",
            "将按当前的读音词典提示词进行两轮 API 审校，生成并应用到所选任务。\n"
            "会重置已有 TTS 段，但不会重新生图；之后点击“重做 TTS”即可。继续吗？",
        ):
            return
        # Use the settings the operator currently sees, including a just-edited
        # dictionary prompt, before the background API calls begin.
        self._apply_config_form()

        def worker():
            results = []
            errors = []
            for job_id in ids:
                try:
                    results.append(pr.generate_pronunciation_dictionary_for_job(job_id))
                except Exception as exc:
                    errors.append(f"{job_id}: {redact_secret_text(exc)}")

            def finish():
                self._refresh_jobs()
                self._update_log()
                if errors:
                    messagebox.showerror("生成读音词典失败", "\n".join(errors))
                if results:
                    terms = sum(int(item.get("entries") or 0) for item in results)
                    reset = sum(int(item.get("reset_segments") or 0) for item in results)
                    messagebox.showinfo(
                        "读音词典已应用",
                        f"已为 {len(results)} 个任务生成 {terms} 条读音，并重置 {reset} 个 TTS 段。\n"
                        "现在右键任务选择“重试 → 重做 TTS”，将复用现有图片重新配音。",
                    )

            self.root.after(0, finish)

        threading.Thread(target=worker, daemon=True).start()

    def _create_queued_job(
        self,
        title: str,
        input_text: str,
        dictionary_path: str | None = None,
        imported_audio_path: str | None = None,
        project_id: str = "",
        project_episode: int = 0,
    ) -> str:
        source = Path(str(input_text)).expanduser()
        if source.is_file():
            try:
                source_key = str(source.resolve())
            except OSError:
                source_key = str(source.absolute())
            duplicates = []
            for row in pr.list_jobs(limit=10000):
                status = pr.load_status(str(row.get("job_id") or ""), include_worker=True)
                previous = str(status.get("source_path") or status.get("input") or "").strip()
                if not previous:
                    continue
                try:
                    previous_key = str(Path(previous).expanduser().resolve())
                except OSError:
                    previous_key = previous
                if previous_key == source_key:
                    duplicates.append(status)
            if duplicates:
                running = [item for item in duplicates if item.get("worker_alive")]
                if running:
                    messagebox.showwarning(
                        "任务正在制作",
                        f"“{source.name}”已经有正在制作的任务，不能覆盖。\n"
                        "请等待它结束，或先在任务队列中停止该任务后再重新导入。",
                    )
                    return ""
                replace = messagebox.askyesno(
                    "发现重复导入",
                    f"“{source.name}”已经导入过 {len(duplicates)} 次。\n\n"
                    "选择“是”：删除旧任务并重新制作。\n"
                    "选择“否”：跳过这次导入。",
                    icon=messagebox.WARNING,
                )
                if not replace:
                    return ""
                for item in duplicates:
                    try:
                        pr.delete_job(str(item.get("job_id") or ""))
                    except Exception as exc:
                        messagebox.showerror("覆盖失败", f"无法删除旧任务：\n{exc}")
                        return ""
        output_basename = pr.safe_job_name(title, fallback="article")
        job_id = pr.new_named_job_id(output_basename)
        job_dir = pr.job_dir_for(job_id)
        pr.write_status(
            job_dir,
            job_id=job_id,
            title=title,
            input=input_text,
            output_basename=output_basename,
            source_path=input_text if Path(str(input_text)).is_file() else "",
            source_directory=str(Path(input_text).parent) if Path(str(input_text)).is_file() else "",
            stage="pending",
            progress=0.0,
        )
        pr.append_log(job_dir, f"imported and waiting for manual start: {title}")
        if project_id:
            try:
                pr.assign_job_to_project(
                    job_id,
                    project_id,
                    episode=project_episode,
                    source_path=input_text if source.is_file() else "",
                )
            except Exception as exc:
                try:
                    pr.delete_job(job_id)
                except Exception:
                    pass
                messagebox.showerror("加入小说项目失败", f"任务未创建：\n{exc}")
                self._refresh_jobs()
                return ""
        else:
            pr.register_imported_series_job(job_id, input_text)
        selected_dictionary = (
            self.pronunciation_dictionary_var.get().strip()
            if dictionary_path is None
            else str(dictionary_path).strip()
        )
        if imported_audio_path:
            try:
                pr.attach_imported_audio(job_id, imported_audio_path)
            except Exception as exc:
                try:
                    pr.delete_job(job_id)
                except Exception:
                    pass
                messagebox.showerror("导入 MP3 失败", f"任务未创建：\n{exc}")
                self._refresh_jobs()
                return ""
        if selected_dictionary:
            try:
                self._attach_pronunciation_dictionary_with_choices(job_id, selected_dictionary)
            except Exception as exc:
                messagebox.showerror("附加读音词典失败", f"任务已加入队列，但词典附加失败：\n{exc}")
        self._refresh_jobs()
        return job_id

    def _selected_job_ids(self) -> list[str]:
        # Tree row IDs always retain the full job ID even though the first
        # visible column is abbreviated for readability.
        return [str(iid) for iid in self.job_tree.selection()]

    def _mark_selected_jobs_youtube_uploaded(self):
        """Persist an operator-confirmed upload success for selected tasks."""
        ids = self._selected_job_ids()
        if not ids:
            return
        errors: list[str] = []
        for job_id in ids:
            try:
                job_dir = pr.job_dir_for(job_id)
                pr.write_status(
                    job_dir,
                    youtube_manually_marked_uploaded=True,
                    upload_error="",
                )
                pr.append_log(job_dir, "YouTube manually marked uploaded by user")
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        if errors:
            messagebox.showerror("更新 YouTube 状态失败", "\n".join(errors))

    def _show_job_context_menu(self, event):
        """Select the clicked row (without losing a multi-selection) and show actions."""
        if self.job_tree.identify_region(event.x, event.y) == "heading":
            self._show_job_column_menu(event)
            return "break"
        row_id = self.job_tree.identify_row(event.y)
        if not row_id:
            return "break"
        if row_id not in self.job_tree.selection():
            self.job_tree.selection_set(row_id)
        self.job_tree.focus(row_id)
        self.job_context_menu.entryconfigure(
            self._youtube_mark_uploaded_menu_index,
            state=tk.NORMAL if self._is_youtube_context_column(event) else tk.DISABLED,
        )
        self.job_context_menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def _is_youtube_context_column(self, event) -> bool:
        """Whether a queue context click originated from the YouTube column."""
        column = self.job_tree.identify_column(event.x)
        try:
            return str(self.job_tree.column(column, "id") or "") == "youtube"
        except tk.TclError:
            return False

    def _job_table_layout(self) -> tuple[list[str], list[str]]:
        """Return validated column order and the subset currently displayed."""
        columns = list(self._job_table_columns)
        raw_order = config.get("job_table_column_order", [])
        order = [column for column in raw_order if column in columns] if isinstance(raw_order, list) else []
        order.extend(column for column in columns if column not in order)
        raw_visible = config.get("job_table_visible_columns", [])
        visible = [column for column in raw_visible if column in order] if isinstance(raw_visible, list) else []
        # Older saved layouts predate the appointment/upload detail columns.
        # Insert them at the expected position without discarding an
        # operator's other order.
        for layout in (order, visible):
            if "youtube" not in layout:
                continue
            for column in ("scheduled_at", "channel", "uploaded_at"):
                if column not in layout:
                    layout.insert(layout.index("youtube"), column)
        # An empty saved value is the default, rather than an intentionally
        # empty table.  The latter would leave no way to operate the queue.
        if not visible:
            visible = list(order)
        return order, visible

    def _apply_job_table_columns(self):
        order, visible = self._job_table_layout()
        self.job_tree.configure(displaycolumns=visible)

    def _save_job_table_columns(self, order: list[str], visible: list[str]):
        config.set("job_table_column_order", order)
        config.set("job_table_visible_columns", visible)
        try:
            config.save()
        except OSError:
            pass
        self.job_tree.configure(displaycolumns=visible)
        self.root.after_idle(self._refresh_job_table_display)

    def _show_job_column_menu(self, event):
        """Provide Explorer-like column visibility controls from the header."""
        order, visible = self._job_table_layout()
        visible_set = set(visible)
        menu = tk.Menu(self.root, tearoff=False)
        variables = []
        for column in order:
            variable = tk.BooleanVar(value=column in visible_set)
            variables.append(variable)
            menu.add_checkbutton(
                label=self._job_table_headings[column],
                variable=variable,
                command=lambda col=column, var=variable: self._toggle_job_table_column(col, var.get()),
            )
        menu.add_separator()
        menu.add_command(label="调整列顺序…", command=self._show_job_column_order_dialog)
        # Keep variables alive for as long as Tk may invoke their callbacks.
        self._job_column_menu_vars = variables
        menu.tk_popup(event.x_root, event.y_root)

    def _toggle_job_table_column(self, column: str, show: bool):
        order, visible = self._job_table_layout()
        if show and column not in visible:
            visible.append(column)
        elif not show and column in visible:
            if len(visible) == 1:
                messagebox.showinfo("至少保留一列", "任务表格至少需要显示一列。")
                return
            visible.remove(column)
        self._save_job_table_columns(order, [item for item in order if item in visible])

    def _show_job_column_order_dialog(self):
        """Let the operator reorder the visible queue columns without dragging."""
        _order, visible = self._job_table_layout()
        dialog = tk.Toplevel(self.root)
        dialog.title("调整任务表格列顺序")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text="选择一列后用上下按钮调整位置：").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        listbox = tk.Listbox(body, height=min(10, max(3, len(visible))), exportselection=False)
        listbox.grid(row=1, column=0, rowspan=2, sticky="nsew")
        for column in visible:
            listbox.insert(tk.END, self._job_table_headings[column])
        if visible:
            listbox.selection_set(0)

        def move(delta: int):
            selected = listbox.curselection()
            if not selected:
                return
            index = selected[0]
            destination = index + delta
            if not 0 <= destination < len(visible):
                return
            visible[index], visible[destination] = visible[destination], visible[index]
            label = listbox.get(index)
            listbox.delete(index)
            listbox.insert(destination, label)
            listbox.selection_set(destination)

        ttk.Button(body, text="上移", command=lambda: move(-1)).grid(row=1, column=1, sticky="ew", padx=(8, 0))
        ttk.Button(body, text="下移", command=lambda: move(1)).grid(row=2, column=1, sticky="ew", padx=(8, 0))

        def save():
            order, _visible = self._job_table_layout()
            hidden = [column for column in order if column not in visible]
            self._save_job_table_columns(visible + hidden, visible)
            dialog.destroy()

        actions = ttk.Frame(body)
        actions.grid(row=3, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(actions, text="取消", command=dialog.destroy).pack(side=tk.RIGHT)
        ttk.Button(actions, text="确定", command=save, style="Primary.TButton").pack(side=tk.RIGHT, padx=(0, 6))
        dialog.grab_set()

    def _require_single_selected_job(self, action: str) -> str | None:
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", f"请先选择一个任务再{action}。")
            return None
        if len(ids) > 1:
            messagebox.showwarning("只能选择一个任务", f"{action}一次只能处理一个任务，请只选择一个任务。")
            return None
        return ids[0]

    def _bind_unassigned_jobs_before_start(self, job_ids: list[str]) -> bool:
        """Require a durable configuration snapshot before dispatching new work."""
        missing = [
            job_id for job_id in job_ids
            if job_id and not str(pr.load_status(job_id, include_worker=False).get("assigned_profile") or "").strip()
        ]
        if not missing:
            return True
        profiles = config.list_profiles()
        if not profiles:
            messagebox.showerror("没有可用配置", "请先创建并保存一个流水线配置方案。")
            return False
        selected = str(config.get("active_profile", "") or "").strip()
        selected = selected if selected in profiles else profiles[0]
        choice = {"value": ""}
        dialog = tk.Toplevel(self.root)
        dialog.title("未绑定流水线配置")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=14)
        body.pack(fill=tk.BOTH, expand=True)
        ttk.Label(body, text=f"有 {len(missing)} 个待启动任务尚未绑定配置。\n请选择方案后“套用并启动”。").pack(anchor=tk.W)
        variable = tk.StringVar(value=selected)
        ttk.Combobox(body, textvariable=variable, values=profiles, state="readonly", width=32).pack(fill=tk.X, pady=(10, 12))
        actions = ttk.Frame(body)
        actions.pack(fill=tk.X)
        ttk.Button(actions, text="暂不执行", command=dialog.destroy).pack(side=tk.RIGHT)
        ttk.Button(actions, text="套用并启动", style="Primary.TButton", command=lambda: (choice.__setitem__("value", variable.get()), dialog.destroy())).pack(side=tk.RIGHT, padx=(0, 6))
        dialog.grab_set()
        dialog.wait_window()
        if not choice["value"]:
            return False
        try:
            pr.apply_profile_to_jobs(missing, choice["value"])
            config.load_profile(choice["value"])
            self.profile_var.set(choice["value"])
            self._refresh_config_form()
            return True
        except Exception as exc:
            messagebox.showerror("套用方案失败", str(exc))
            return False

    def _start_selected(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择要启动的任务。")
            return
        if not self._bind_unassigned_jobs_before_start(ids):
            return
        if len(ids) == 1:
            self._start_job(ids[0], selected_job_ids=ids)
            return

        # A multi-selection is one production batch: launch its first
        # runnable task and leave every later task in the durable queue.  Do
        # not call _start_job repeatedly here, otherwise the configured
        # concurrency limit can make several selected jobs look like they all
        # started at once.
        start_job_id = ""
        queued = 0
        skipped = 0
        for job_id in ids:
            status = pr.load_status(job_id)
            if status.get("worker_alive"):
                skipped += 1
                continue
            if not str(status.get("input") or "").strip():
                skipped += 1
                continue
            if not start_job_id:
                start_job_id = job_id
                continue
            pr.clear_worker_pid(job_id)
            pr.write_status(
                pr.job_dir_for(job_id),
                job_id=job_id,
                stage="queued",
                worker_pid=None,
                error="",
                queued_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            pr.append_log(pr.job_dir_for(job_id), "queued by batch '启动选中'")
            queued += 1

        if not start_job_id:
            messagebox.showwarning("无法启动", "所选任务正在运行或缺少输入内容。")
            return
        self._start_job(start_job_id, selected_job_ids=ids)
        self._refresh_jobs()
        if queued or skipped:
            detail = []
            if queued:
                detail.append(f"已启动 1 个任务，其余 {queued} 个已进入队列")
            if skipped:
                detail.append(f"跳过 {skipped} 个正在运行或缺少输入的任务")
            messagebox.showinfo("批量启动", "；".join(detail) + "。")

    def _start_jobs(self):
        """Start selected jobs, or every pending job when nothing is selected."""
        if self._selected_job_ids():
            self._start_selected()
        else:
            self._start_all_pending()

    def _continue_selected(self):
        """Resume only incomplete stages, retaining every valid job artifact."""
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择要从失败处继续的任务。")
            return
        # The operator may have just updated an API key, balance-related route,
        # or other visible setting.  Apply it before dispatching: start_worker
        # passes current secrets to the worker while the task snapshot retains
        # the rest of the task's pinned production settings.
        try:
            self._apply_config_form(save_profile=False)
        except Exception as exc:
            messagebox.showerror("继续任务失败", f"无法应用当前接口配置：\n{exc}")
            return
        started = 0
        queued = 0
        for job_id in ids:
            status = pr.load_status(job_id)
            if status.get("worker_alive"):
                messagebox.showwarning("任务正在运行", f"{job_id} 正在运行，无需继续启动。")
                continue
            input_text = str(status.get("input") or "")
            if not input_text:
                messagebox.showwarning("缺少输入", f"{job_id} 没有 input")
                continue
            try:
                _, pid = pr.start_worker(input_text, job_id=job_id, resume=True)
                if pid:
                    started += 1
                else:
                    queued += 1
            except Exception as exc:
                messagebox.showerror("继续任务失败", str(exc))
        self._refresh_jobs()
        if started or queued:
            detail = []
            if started:
                detail.append(f"已从断点启动 {started} 个")
            if queued:
                detail.append(f"已加入等待队列 {queued} 个")
            # Task logs live in each job's log.txt; PipelineGUI has no
            # _append_log method.  Writing there also lets the selected-task
            # log panel show the resume result on its next refresh.
            message = "；".join(detail) + "；已保留已完成的文本、配音和图片，只重试失败或缺失步骤。"
            for job_id in ids:
                pr.append_log(pr.job_dir_for(job_id), message)

    def _ask_batch_schedule_datetimes(self, title: str, ids: list[str], mode: str) -> tuple[list[datetime], str, str, str, list[str], str, bool, int, bool] | None:
        # Keep the scheduler and channel editor on one authoritative saved
        # configuration, even when scheduling starts from the task menu.
        try:
            self._apply_config_form(save_profile=True)
        except Exception as exc:
            messagebox.showerror("无法读取频道方案", f"保存当前配置失败：\n{exc}")
            return None
        now = datetime.now()
        initial = now + timedelta(days=1)
        if mode == "script":
            configured_date = str(config.get("script_schedule_first_date", "") or "")
            configured_time = str(config.get("script_schedule_time", "18:00") or "18:00")
            year, month, day = _split_numeric_date(configured_date, initial)
        else:
            configured_date = str(config.get("youtube_schedule_date", "") or "")
            configured_time = str(config.get("youtube_schedule_time", "18:00") or "18:00")
            year, month, day = _future_numeric_date_parts(configured_date)
        hour, minute = _split_numeric_time(configured_time)
        try:
            base_time = _datetime_from_numeric_parts(year, month, day, hour, minute)
            if base_time <= now + timedelta(minutes=5):
                base_time = initial.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
        except ValueError:
            base_time = initial.replace(hour=18, minute=0, second=0, microsecond=0)

        configuration_names = []
        for configuration_name in config.list_profiles():
            try:
                config.profile_settings(configuration_name)
            except Exception:
                continue
            configuration_names.append(configuration_name)
        if not configuration_names:
            messagebox.showerror("没有可用配置", "请先保存至少一个配置方案，再创建定时任务。")
            return None
        active_configuration = str(config.get("active_profile", "") or "").strip()
        selected_configuration = active_configuration if active_configuration in configuration_names else configuration_names[0]
        channel_profiles: list[dict] = []

        def load_channels(configuration_name: str) -> list[dict]:
            try:
                if configuration_name == str(config.get("active_profile", "") or "").strip():
                    settings = config.as_dict()
                else:
                    _cleaned, settings = config.profile_settings(configuration_name)
            except Exception:
                return []
            return [
                item for item in _parse_upload_profiles(str(settings.get("browser_profiles", "[]") or "[]"))
                if bool(item.get("enabled", True))
            ]

        channel_profiles = load_channels(selected_configuration)
        if not channel_profiles:
            messagebox.showerror("没有可用频道", "所选配置中没有启用的频道方案，请先在“编辑频道上传方案”中启用频道。")
            return None
        profile_names = [str(item.get("name") or "").strip() for item in channel_profiles]

        def known_channel_accounts() -> list[str]:
            """List the local Chrome login profiles without changing their data."""
            accounts = {"Default"}
            for configuration_name in configuration_names:
                for item in load_channels(configuration_name):
                    account = str(item.get("chrome_profile") or "").strip()
                    if account:
                        accounts.add(account)
            try:
                account_root = Path("data/chrome_debug_profiles")
                if account_root.is_dir():
                    accounts.update(item.name for item in account_root.iterdir() if item.is_dir())
            except OSError:
                pass
            return sorted(accounts, key=lambda value: (value != "Default", value.lower()))

        if selected_configuration == active_configuration:
            selected_settings = config.as_dict()
        else:
            _cleaned, selected_settings = config.profile_settings(selected_configuration)
        active_name = str(selected_settings.get("browser_active_profile", "") or "").strip()
        selected_profile_name = active_name if active_name in profile_names else profile_names[0]
        script_items = {
            str(item.get("job_id") or ""): item
            for item in publish_scheduler.load_items(selected_profile_name)
        } if mode == "script" else {}

        previous_grab = self.root.grab_current()
        win = tk.Toplevel(self.root)
        win.title(title)
        win.geometry("940x520")
        win.minsize(760, 360)
        try:
            win.transient(previous_grab if previous_grab is not None else self.root)
        except Exception:
            pass
        outer = ttk.Frame(win, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        schedule_tabs = None
        short_page = None
        if mode == "youtube":
            schedule_tabs = ttk.Notebook(outer)
            schedule_tabs.pack(fill=tk.BOTH, expand=True)
            main_page = ttk.Frame(schedule_tabs, padding=(8, 8, 8, 0))
            short_page = ttk.Frame(schedule_tabs, padding=(8, 8, 8, 0))
            schedule_tabs.add(main_page, text="正片")
            schedule_tabs.add(short_page, text="Short")
            content_parent = main_page
        else:
            content_parent = outer
        ttk.Label(
            content_parent,
            text="左侧是选中的任务，右侧可分别修改年、月、日、时、分。所有输入框只接受数字。",
            foreground="#555",
        ).pack(anchor=tk.W, pady=(0, 8))

        publish_together_var = tk.BooleanVar(value=True)
        short_offset_var = tk.StringVar(value="-5")
        ab_test_enabled_var = tk.BooleanVar(value=bool(selected_settings.get("youtube_ab_test_enabled", False)))

        def make_short_controls(parent, paired_label: str):
            controls = ttk.Frame(parent)
            controls.pack(fill=tk.X, pady=(0, 8))
            ttk.Checkbutton(
                controls, text=paired_label, variable=publish_together_var,
            ).pack(side=tk.LEFT)
            ttk.Label(controls, text="Short 发布时间为：").pack(side=tk.LEFT, padx=(18, 4))
            validate_offset = (
                win.register(lambda value: value in {"", "+", "-"} or value.lstrip("+-").isdigit()),
                "%P",
            )
            ttk.Entry(
                controls, textvariable=short_offset_var, width=7,
                validate="key", validatecommand=validate_offset,
            ).pack(side=tk.LEFT)
            ttk.Label(controls, text="分钟（相对正片）").pack(side=tk.LEFT, padx=(4, 0))

        if mode == "youtube":
            make_short_controls(content_parent, "同时发布 Short")

        channel_bar = ttk.Frame(content_parent)
        channel_bar.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(channel_bar, text="使用配置：").pack(side=tk.LEFT)
        configuration_var = tk.StringVar(value=selected_configuration)
        configuration_picker = ttk.Combobox(
            channel_bar, textvariable=configuration_var, values=configuration_names,
            state="readonly", width=20,
        )
        configuration_picker.pack(side=tk.LEFT, padx=(4, 14))
        ttk.Label(channel_bar, text="目标 YouTube 频道：").pack(side=tk.LEFT)
        channel_var = tk.StringVar(value=selected_profile_name)
        channel_picker = ttk.Combobox(
            channel_bar, textvariable=channel_var, values=profile_names,
            state="readonly", width=28,
        )
        channel_picker.pack(side=tk.LEFT, padx=(4, 14))
        ttk.Label(channel_bar, text="绑定 Chrome 资料：").pack(side=tk.LEFT)
        # A schedule must never be allowed to override this value.  The
        # channel editor owns the mapping: channel scheme -> Chrome profile.
        channel_account_var = tk.StringVar()
        secondary_channel_pickers: list[ttk.Combobox] = []
        ttk.Label(channel_bar, textvariable=channel_account_var, width=18, anchor=tk.W).pack(side=tk.LEFT, padx=(4, 0))

        def refresh_channel_detail(*_args):
            chosen = next(
                (item for item in channel_profiles if str(item.get("name") or "") == channel_var.get()),
                None,
            )
            if chosen is None:
                channel_account_var.set("")
                return
            channel_account_var.set(str(chosen.get("chrome_profile") or "Default"))

        def refresh_configuration_channels(*_args):
            nonlocal channel_profiles
            channel_profiles = load_channels(configuration_var.get().strip())
            names = [str(item.get("name") or "").strip() for item in channel_profiles]
            channel_picker.configure(values=names)
            for picker in secondary_channel_pickers:
                picker.configure(values=names)
            if not names:
                channel_var.set("")
                channel_account_var.set("")
                return
            try:
                selected_name = configuration_var.get().strip()
                if selected_name == str(config.get("active_profile", "") or "").strip():
                    settings = config.as_dict()
                else:
                    _cleaned, settings = config.profile_settings(selected_name)
            except Exception:
                settings = {}
            ab_test_enabled_var.set(bool(settings.get("youtube_ab_test_enabled", False)))
            preferred = str(settings.get("browser_active_profile", "") or "").strip()
            channel_var.set(preferred if preferred in names else names[0])

        channel_var.trace_add("write", refresh_channel_detail)
        configuration_var.trace_add("write", refresh_configuration_channels)
        refresh_channel_detail()

        header = ttk.Frame(content_parent)
        header.pack(fill=tk.X, padx=(2, 18))
        ttk.Label(header, text="文件名", width=46, anchor=tk.W, font=(UI_FONT, UI_SMALL_FONT_SIZE, "bold")).pack(side=tk.LEFT)
        ttk.Label(header, text="定时时间", font=(UI_FONT, UI_SMALL_FONT_SIZE, "bold")).pack(side=tk.LEFT)

        list_wrap = ttk.Frame(content_parent)
        list_wrap.pack(fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(list_wrap, highlightthickness=0)
        scrollbar = ttk.Scrollbar(list_wrap, orient=tk.VERTICAL, command=canvas.yview)
        rows_frame = ttk.Frame(canvas)
        rows_window = canvas.create_window((0, 0), window=rows_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        rows_frame.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(rows_window, width=event.width))

        row_vars: list[dict[str, object]] = []
        drag_state: dict[str, object] = {}

        def numeric_entry(parent, variable: tk.StringVar, width: int, max_digits: int):
            validate = (win.register(lambda value, limit=max_digits: (not value) or (value.isdigit() and len(value) <= limit)), "%P")
            entry = ttk.Entry(parent, textvariable=variable, width=width, validate="key", validatecommand=validate)
            entry.pack(side=tk.LEFT, padx=(4, 1))
            return entry

        for index, job_id in enumerate(ids):
            status = pr.load_status(job_id)
            source = str(status.get("source_path") or status.get("input") or "").strip()
            display_name = Path(source).name if source and Path(source).suffix else str(status.get("title") or job_id)
            scheduled = base_time + timedelta(days=index)
            if mode == "script" and job_id in script_items:
                try:
                    scheduled = datetime.strptime(str(script_items[job_id].get("scheduled_at") or ""), "%Y-%m-%dT%H:%M")
                except ValueError:
                    pass
            else:
                saved_at = str(status.get("publish_scheduled_at") or "")
                if saved_at:
                    try:
                        scheduled = datetime.strptime(saved_at, "%Y-%m-%dT%H:%M")
                    except ValueError:
                        pass
            values = {
                "year": tk.StringVar(value=str(scheduled.year)),
                "month": tk.StringVar(value=str(scheduled.month)),
                "day": tk.StringVar(value=str(scheduled.day)),
                "hour": tk.StringVar(value=str(scheduled.hour)),
                "minute": tk.StringVar(value=str(scheduled.minute)),
            }
            line = ttk.Frame(rows_frame)
            line.pack(fill=tk.X, pady=3)
            row = {"job_id": str(job_id), "name": display_name, "values": values, "line": line}
            row_vars.append(row)
            ttk.Label(line, text=display_name, width=46, anchor=tk.W).pack(side=tk.LEFT)
            numeric_entry(line, values["year"], 6, 4)
            ttk.Label(line, text="年").pack(side=tk.LEFT)
            numeric_entry(line, values["month"], 4, 2)
            ttk.Label(line, text="月").pack(side=tk.LEFT)
            numeric_entry(line, values["day"], 4, 2)
            ttk.Label(line, text="日").pack(side=tk.LEFT)
            numeric_entry(line, values["hour"], 4, 2)
            ttk.Label(line, text="时").pack(side=tk.LEFT)
            numeric_entry(line, values["minute"], 4, 2)
            ttk.Label(line, text="分").pack(side=tk.LEFT)

            # Rows can be reordered without changing the selected task set.
            def begin_drag(event, current=row):
                drag_state["row"] = current
                drag_state["y"] = event.y_root

            def finish_drag(event, current=row):
                if drag_state.get("row") is not current:
                    return
                try:
                    old_index = row_vars.index(current)
                except ValueError:
                    return
                target_y = event.y_root
                new_index = old_index
                for index, candidate in enumerate(row_vars):
                    candidate_line = candidate["line"]
                    if candidate_line is current["line"]:
                        continue
                    midpoint = candidate_line.winfo_rooty() + max(1, candidate_line.winfo_height()) // 2
                    if target_y < midpoint:
                        new_index = index
                        break
                    new_index = index
                if new_index != old_index:
                    row_vars.pop(old_index)
                    row_vars.insert(new_index, current)
                    for ordered in row_vars:
                        ordered["line"].pack_forget()
                        ordered["line"].pack(fill=tk.X, pady=3)
                        short_line = ordered.get("short_line")
                        if short_line is not None:
                            short_line.pack_forget()
                            short_line.pack(fill=tk.X, pady=3)
                drag_state.clear()

            def delete_row(current=row):
                if current not in row_vars:
                    return
                if not messagebox.askyesno("移除定时任务", f"确定从本次定时列表中移除“{current['name']}”吗？", parent=win):
                    return
                row_vars.remove(current)
                current["line"].destroy()
                short_line = current.get("short_line")
                if short_line is not None:
                    short_line.destroy()

            row_menu = tk.Menu(win, tearoff=False)
            row_menu.add_command(label="删除这个定时任务", command=lambda current=row: delete_row(current))

            def show_row_menu(event, menu=row_menu):
                menu.tk_popup(event.x_root, event.y_root)
                return "break"

            # Do not bind the drag handlers to Entry widgets.  A normal click
            # while editing a date/time field must not be interpreted as a row
            # reorder, otherwise releasing the mouse can move the row and make
            # the value being edited appear to jump between fields.
            for widget in (line, *line.winfo_children()):
                widget.bind("<Button-3>", show_row_menu, add="+")
                widget.bind("<Button-2>", show_row_menu, add="+")
                widget.bind("<Control-Button-1>", show_row_menu, add="+")
                if not isinstance(widget, (tk.Entry, ttk.Entry)):
                    widget.bind("<ButtonPress-1>", begin_drag, add="+")
                    widget.bind("<ButtonRelease-1>", finish_drag, add="+")

        def read_row_datetime(row) -> datetime:
            values = row["values"]
            return _datetime_from_numeric_parts(
                values["year"].get(), values["month"].get(), values["day"].get(),
                values["hour"].get(), values["minute"].get(),
            )

        def refresh_short_times(*_args):
            try:
                offset = int(short_offset_var.get().strip())
            except ValueError:
                offset = 0
            for current in row_vars:
                short_values = current.get("short_values")
                if not isinstance(short_values, dict):
                    continue
                try:
                    target = read_row_datetime(current) + timedelta(minutes=offset)
                    parts = (target.year, target.month, target.day, target.hour, target.minute)
                    for key, value in zip(("year", "month", "day", "hour", "minute"), parts):
                        short_values[key].set(str(value))
                except ValueError:
                    for value in short_values.values():
                        value.set("")

        if short_page is not None:
            ttk.Label(
                short_page,
                text="Short 的年月日时分由正片定时时间和上方偏移分钟自动计算，不可直接修改。",
                foreground="#555",
            ).pack(anchor=tk.W, pady=(0, 8))
            make_short_controls(short_page, "同时发布正片")
            short_channel_bar = ttk.Frame(short_page)
            short_channel_bar.pack(fill=tk.X, pady=(0, 8))
            ttk.Label(short_channel_bar, text="使用配置：").pack(side=tk.LEFT)
            ttk.Combobox(
                short_channel_bar, textvariable=configuration_var, values=configuration_names,
                state="readonly", width=20,
            ).pack(side=tk.LEFT, padx=(4, 14))
            ttk.Label(short_channel_bar, text="目标 YouTube 频道：").pack(side=tk.LEFT)
            short_channel_picker = ttk.Combobox(
                short_channel_bar, textvariable=channel_var, values=profile_names,
                state="readonly", width=28,
            )
            short_channel_picker.pack(side=tk.LEFT, padx=(4, 14))
            secondary_channel_pickers.append(short_channel_picker)
            ttk.Label(short_channel_bar, text="绑定 Chrome 资料：").pack(side=tk.LEFT)
            ttk.Label(short_channel_bar, textvariable=channel_account_var, width=18, anchor=tk.W).pack(side=tk.LEFT, padx=(4, 0))

            short_header = ttk.Frame(short_page)
            short_header.pack(fill=tk.X, padx=(2, 18))
            ttk.Label(short_header, text="文件名", width=46, anchor=tk.W, font=(UI_FONT, UI_SMALL_FONT_SIZE, "bold")).pack(side=tk.LEFT)
            ttk.Label(short_header, text="Short 定时时间", font=(UI_FONT, UI_SMALL_FONT_SIZE, "bold")).pack(side=tk.LEFT)
            short_list_wrap = ttk.Frame(short_page)
            short_list_wrap.pack(fill=tk.BOTH, expand=True)
            short_canvas = tk.Canvas(short_list_wrap, highlightthickness=0)
            short_scrollbar = ttk.Scrollbar(short_list_wrap, orient=tk.VERTICAL, command=short_canvas.yview)
            short_rows_frame = ttk.Frame(short_canvas)
            short_rows_window = short_canvas.create_window((0, 0), window=short_rows_frame, anchor="nw")
            short_canvas.configure(yscrollcommand=short_scrollbar.set)
            short_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            short_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            short_rows_frame.bind("<Configure>", lambda _event: short_canvas.configure(scrollregion=short_canvas.bbox("all")))
            short_canvas.bind("<Configure>", lambda event: short_canvas.itemconfigure(short_rows_window, width=event.width))

            for current in row_vars:
                short_values = {key: tk.StringVar() for key in ("year", "month", "day", "hour", "minute")}
                current["short_values"] = short_values
                short_line = ttk.Frame(short_rows_frame)
                short_line.pack(fill=tk.X, pady=3)
                current["short_line"] = short_line
                status = pr.load_status(str(current["job_id"]))
                short_path = Path(str(status.get("short_video") or pr.short_video_output_path(pr.job_dir_for(str(current["job_id"])))))
                short_name = short_path.name if short_path.exists() else f"{current['name']}（Short 未生成）"
                ttk.Label(short_line, text=short_name, width=46, anchor=tk.W).pack(side=tk.LEFT)
                for key, suffix, width in (
                    ("year", "年", 6), ("month", "月", 4), ("day", "日", 4),
                    ("hour", "时", 4), ("minute", "分", 4),
                ):
                    ttk.Entry(short_line, textvariable=short_values[key], width=width, state="readonly").pack(side=tk.LEFT, padx=(4, 1))
                    ttk.Label(short_line, text=suffix).pack(side=tk.LEFT)
            short_offset_var.trace_add("write", refresh_short_times)
            for current in row_vars:
                for value in current["values"].values():
                    value.trace_add("write", refresh_short_times)
            refresh_short_times()

        actions = ttk.Frame(outer)
        actions.pack(fill=tk.X, pady=(10, 0))

        def sync_part(key: str):
            if not row_vars:
                return
            value = row_vars[0]["values"][key].get()
            for row in row_vars[1:]:
                row["values"][key].set(value)

        def arrange_24_hours():
            if not row_vars:
                return
            first = row_vars[0]["values"]
            try:
                first_time = _datetime_from_numeric_parts(
                    first["year"].get(), first["month"].get(), first["day"].get(),
                    first["hour"].get(), first["minute"].get(),
                )
            except ValueError as exc:
                messagebox.showerror("第一个视频时间不正确", str(exc), parent=win)
                return
            for index, row in enumerate(row_vars):
                values = row["values"]
                scheduled = first_time + timedelta(hours=24 * index)
                values["year"].set(str(scheduled.year))
                values["month"].set(str(scheduled.month))
                values["day"].set(str(scheduled.day))
                values["hour"].set(str(scheduled.hour))
                values["minute"].set(str(scheduled.minute))

        main_action_buttons = [
            ttk.Button(actions, text="同步所有年份", command=lambda: sync_part("year")),
            ttk.Button(actions, text="同步所有月份", command=lambda: sync_part("month")),
            ttk.Button(actions, text="从第一个视频开始每24小时排列", command=arrange_24_hours),
        ]
        main_action_buttons[0].pack(side=tk.LEFT)
        main_action_buttons[1].pack(side=tk.LEFT, padx=(6, 0))
        main_action_buttons[2].pack(side=tk.LEFT, padx=(6, 0))
        if mode == "youtube":
            ttk.Checkbutton(actions, text="开启 A/B 测试", variable=ab_test_enabled_var).pack(side=tk.LEFT, padx=(18, 0))
        if schedule_tabs is not None and short_page is not None:
            def refresh_page_actions(_event=None):
                state = "disabled" if schedule_tabs.select() == str(short_page) else "normal"
                for button in main_action_buttons:
                    button.configure(state=state)
            schedule_tabs.bind("<<NotebookTabChanged>>", refresh_page_actions)

        result: dict[str, object] = {}

        def accept():
            chosen_configuration = configuration_var.get().strip()
            if chosen_configuration not in configuration_names:
                messagebox.showerror("请选择配置", "请选择要使用的配置方案。", parent=win)
                return
            chosen_profile = channel_var.get().strip()
            channel_names = [str(item.get("name") or "").strip() for item in channel_profiles]
            if chosen_profile not in channel_names:
                messagebox.showerror("请选择频道", "请选择要使用的频道方案。", parent=win)
                return
            chosen = next(
                (item for item in channel_profiles if str(item.get("name") or "").strip() == chosen_profile),
                None,
            )
            chosen_account = str((chosen or {}).get("chrome_profile") or "").strip()
            if not chosen_account:
                messagebox.showerror("频道方案不完整", "该频道方案没有绑定 Chrome 资料，请回到“编辑频道上传方案”设置。", parent=win)
                return
            primary_page = "main"
            if schedule_tabs is not None and short_page is not None and schedule_tabs.select() == str(short_page):
                primary_page = "short"
            try:
                short_offset = int(short_offset_var.get().strip())
            except ValueError:
                messagebox.showerror("Short 发布时间不正确", "Short 发布时间必须填写整数分钟，例如 -5 或 +5。", parent=win)
                return
            publish_short = primary_page == "short" or publish_together_var.get()
            scheduled_rows = []
            for index, row in enumerate(row_vars):
                values = row["values"]
                try:
                    scheduled = _datetime_from_numeric_parts(
                        values["year"].get(), values["month"].get(), values["day"].get(),
                        values["hour"].get(), values["minute"].get(),
                    )
                except ValueError as exc:
                    messagebox.showerror("定时时间不正确", f"第 {index + 1} 行：{exc}", parent=win)
                    return
                if scheduled <= datetime.now() + timedelta(minutes=5):
                    messagebox.showerror("定时时间太近", f"第 {index + 1} 行必须至少晚于当前时间 5 分钟。", parent=win)
                    return
                if publish_short:
                    short_video = Path(str(
                        pr.load_status(str(row["job_id"])).get("short_video")
                        or pr.short_video_output_path(pr.job_dir_for(str(row["job_id"])))
                    ))
                    if not short_video.exists() or short_video.stat().st_size < 100:
                        messagebox.showerror("Short 尚未完成", f"第 {index + 1} 行没有可上传的 Short 视频。", parent=win)
                        return
                    if primary_page == "short" and not publish_together_var.get():
                        receipt = pr._read_json(pr.job_dir_for(str(row["job_id"])) / "upload_result.json", {})
                        if not isinstance(receipt, dict) or not str(receipt.get("title") or "").strip():
                            messagebox.showerror(
                                "没有正片上传标题",
                                f"第 {index + 1} 行尚无正片实际上传标题；请勾选“同时发布正片”，或先完成正片上传。",
                                parent=win,
                            )
                            return
                    short_scheduled = scheduled + timedelta(minutes=short_offset)
                    if short_scheduled <= datetime.now() + timedelta(minutes=5):
                        messagebox.showerror("Short 定时时间太近", f"第 {index + 1} 行的 Short 时间必须至少晚于当前时间 5 分钟。", parent=win)
                        return
                scheduled_rows.append(scheduled)
            result["values"] = scheduled_rows
            result["job_ids"] = [str(row["job_id"]) for row in row_vars]
            result["configuration_name"] = chosen_configuration
            result["profile_name"] = chosen_profile
            result["channel_account"] = chosen_account
            result["primary_page"] = primary_page
            result["publish_together"] = bool(publish_together_var.get())
            result["short_offset"] = short_offset
            result["ab_test_enabled"] = bool(ab_test_enabled_var.get()) if mode == "youtube" else False
            win.destroy()

        ttk.Button(actions, text="确定", style="Primary.TButton", command=accept).pack(side=tk.RIGHT)
        ttk.Button(actions, text="取消", command=win.destroy).pack(side=tk.RIGHT, padx=(0, 6))
        win.bind("<Escape>", lambda _event: win.destroy())
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        try:
            # On macOS a nested modal must be visible before taking the grab.
            # Otherwise the channel editor keeps the grab and every button in
            # this window, including Cancel, appears unresponsive.
            win.wait_visibility()
            win.grab_set()
            win.focus_force()
            self.root.wait_window(win)
        finally:
            try:
                if previous_grab is not None and previous_grab.winfo_exists():
                    previous_grab.grab_set()
                    previous_grab.focus_force()
            except Exception:
                pass
        return make_schedule_choice(result)

    def _switch_active_channel_schedule_mode(self, mode: str, scheduled: datetime,
                                             profile_name_override: str = "") -> str | None:
        if mode not in {"youtube", "script"}:
            raise ValueError(f"unsupported schedule mode: {mode}")
        profiles = _parse_upload_profiles(str(config.get("browser_profiles", "[]") or "[]"))
        active_name = str(config.get("browser_active_profile", "") or "").strip()
        selected_name = str(profile_name_override or active_name).strip()
        profile = next((item for item in profiles if str(item.get("name") or "") == selected_name), None)
        if profile is None:
            messagebox.showerror("没有频道方案", "请先在“编辑频道上传方案”中建立并选择频道。")
            return None
        current_mode = str(profile.get("publish_mode") or "immediate")
        target_label = "油管内定时" if mode == "youtube" else "脚本内定时"
        if current_mode != mode:
            labels = {"immediate": "直接发布", "script": "脚本内定时", "youtube": "油管内定时"}
            if not messagebox.askyesno(
                "切换发布方式",
                f"当前频道正在使用“{labels.get(current_mode, current_mode)}”。\n\n"
                f"确定切换至“{target_label}”并锁定其他冲突设置吗？",
            ):
                return None
        profile["publish_mode"] = mode
        if mode == "youtube":
            profile["youtube_schedule_date"] = scheduled.strftime("%Y-%m-%d")
            profile["youtube_schedule_time"] = scheduled.strftime("%H:%M")
            profile["youtube_schedule_timezone"] = str(profile.get("youtube_schedule_timezone") or "Asia/Tokyo")
        else:
            profile["script_schedule_first_date"] = scheduled.strftime("%Y-%m-%d")
            profile["script_schedule_time"] = scheduled.strftime("%H:%M")
            profile["script_schedule_interval_hours"] = 24
            profile["script_schedule_timezone"] = str(profile.get("script_schedule_timezone") or "Asia/Tokyo")
            profile["script_manual_queue"] = True
        encoded = json.dumps(profiles, ensure_ascii=False)
        config.set("browser_profiles", encoded)
        config.set("browser_active_profile", str(profile.get("name") or selected_name))
        config.set("browser_upload_all_profiles", False)
        config.set("youtube_publish_mode", mode)
        config.set("youtube_schedule_enabled", mode == "youtube")
        if mode == "youtube":
            config.set("youtube_schedule_date", scheduled.strftime("%Y-%m-%d"))
            config.set("youtube_schedule_time", scheduled.strftime("%H:%M"))
            config.set("youtube_schedule_timezone", str(profile.get("youtube_schedule_timezone") or "Asia/Tokyo"))
        else:
            config.set("script_schedule_first_date", scheduled.strftime("%Y-%m-%d"))
            config.set("script_schedule_time", scheduled.strftime("%H:%M"))
            config.set("script_schedule_interval_hours", 24)
            config.set("script_schedule_timezone", str(profile.get("script_schedule_timezone") or "Asia/Tokyo"))
        config.set("upload_enabled", True)
        config.save()
        for key, value in (
            ("browser_profiles", encoded),
            ("browser_active_profile", str(profile.get("name") or selected_name)),
            ("browser_upload_all_profiles", "关闭"),
            ("youtube_publish_mode", mode),
            ("youtube_schedule_enabled", "开启" if mode == "youtube" else "关闭"),
            ("upload_enabled", "开启"),
        ):
            if key in getattr(self, "vars", {}):
                self.vars[key].set(value)
        mode_values = (
            (
                ("youtube_schedule_date", scheduled.strftime("%Y-%m-%d")),
                ("youtube_schedule_time", scheduled.strftime("%H:%M")),
            )
            if mode == "youtube"
            else (
                ("script_schedule_first_date", scheduled.strftime("%Y-%m-%d")),
                ("script_schedule_time", scheduled.strftime("%H:%M")),
                ("script_schedule_interval_hours", "24"),
            )
        )
        for key, value in mode_values:
            if key in getattr(self, "vars", {}):
                self.vars[key].set(value)
        return str(profile.get("name") or selected_name)

    def _confirm_reschedule_jobs(self, ids: list[str]) -> bool:
        queue_by_job = {
            str(item.get("job_id") or ""): item
            for item in publish_scheduler.load_items()
            if str(item.get("state") or "pending") not in {"published"}
        }
        reminders = []
        for job_id in ids:
            status = pr.load_status(job_id)
            mode = str(status.get("publish_schedule_mode") or "")
            scheduled_at = str(status.get("publish_scheduled_at") or "")
            youtube_url = str(status.get("youtube_url") or "").strip()
            if job_id in queue_by_job:
                item = queue_by_job[job_id]
                reminders.append(
                    f"{job_id}：脚本内定时 {str(item.get('scheduled_at') or '').replace('T', ' ')}"
                )
            elif mode and scheduled_at:
                reminders.append(f"{job_id}：{'油管内定时' if mode == 'youtube' else '脚本内定时'} {scheduled_at.replace('T', ' ')}")
            elif bool(status.get("youtube_manually_marked_uploaded")):
                reminders.append(f"{job_id}：已手动标记为上传成功")
            elif youtube_url:
                reminders.append(f"{job_id}：已经上传 {youtube_url}")
            upload_result = pr.job_dir_for(job_id) / "upload_result.json"
            if upload_result.exists():
                try:
                    payload = json.loads(upload_result.read_text(encoding="utf-8"))
                except Exception:
                    payload = {}
                if isinstance(payload, dict) and str(payload.get("publish_mode") or "") == "scheduled":
                    result_time = str(payload.get("scheduled_at") or scheduled_at).replace("T", " ")
                    if not any(line.startswith(f"{job_id}：") for line in reminders):
                        reminders.append(f"{job_id}：油管内定时 {result_time}")
        if not reminders:
            return True
        return messagebox.askyesno(
            "检测到定时发布记录",
            "以下任务已经上传或设置过定时：\n\n"
            + "\n".join(reminders)
            + "\n\n请注意是否会造成重复上传。\n\n确定重新发布定时任务吗？",
            icon=messagebox.WARNING,
        )

    def _enqueue_youtube_schedule_requests(
        self,
        ids: list[str],
        scheduled_rows: list[datetime],
        configuration_name: str,
        profile_name: str,
        timezone_text: str,
        publish_main: bool,
        publish_short: bool,
        short_offset_minutes: int,
        ab_test_enabled: bool,
    ) -> list[dict]:
        """Persist confirmed Studio submissions without claiming browser ownership."""
        if len(ids) != len(scheduled_rows):
            raise ValueError("定时任务和定时时间数量不一致")
        entries = []
        for job_id, target in zip(ids, scheduled_rows):
            entries.append({
                "job_id": str(job_id),
                "configuration_name": str(configuration_name),
                "profile_name": str(profile_name),
                "scheduled_at": target.strftime("%Y-%m-%dT%H:%M"),
                "timezone": str(timezone_text),
                "publish_main": bool(publish_main),
                "publish_short": bool(publish_short),
                "short_offset_minutes": int(short_offset_minutes),
                "ab_test_enabled": bool(ab_test_enabled),
            })
        rows = youtube_schedule_queue.enqueue(entries)
        for job_id, target in zip(ids, scheduled_rows):
            updates = {
                "publish_schedule_mode": "youtube",
                "publish_scheduled_at": target.strftime("%Y-%m-%dT%H:%M"),
                "publish_schedule_profile": profile_name,
                "publish_config_profile": configuration_name,
                "publish_schedule_timezone": timezone_text,
                "publish_schedule_state": "queued",
                "publish_schedule_error": "",
            }
            if publish_short:
                updates.update({
                    "short_scheduled_at": (target + timedelta(minutes=short_offset_minutes)).strftime("%Y-%m-%dT%H:%M"),
                    "short_schedule_state": "queued",
                    "short_upload_error": "",
                })
            pr.write_status(pr.job_dir_for(job_id), **updates)
        return rows

    def _schedule_selected_jobs_on_youtube(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择一个或多个已经完成的视频。")
            return
        ids.sort(key=lambda job_id: self.job_tree.index(job_id) if self.job_tree.exists(job_id) else 10**9)
        invalid = []
        for job_id in ids:
            status = pr.load_status(job_id)
            video = Path(str(status.get("video") or pr.video_output_path(pr.job_dir_for(job_id))))
            if status.get("worker_alive") or not video.exists() or video.stat().st_size < 100:
                invalid.append(job_id)
        if invalid:
            messagebox.showwarning("视频尚未完成", "以下任务还没有可上传的成片：\n" + "\n".join(invalid))
            return
        if not self._confirm_reschedule_jobs(ids):
            return
        schedule_choice = self._ask_batch_schedule_datetimes("油管内定时任务", ids, "youtube")
        if not schedule_choice:
            return
        (
            scheduled_rows, selected_configuration_name, selected_profile_name,
            selected_channel_account, ids, primary_page, publish_together,
            short_offset_minutes, ab_test_enabled,
        ) = schedule_choice
        publish_main = primary_page == "main" or publish_together
        publish_short = primary_page == "short" or publish_together
        try:
            _cleaned, selected_settings = config.profile_settings(selected_configuration_name)
        except Exception as exc:
            messagebox.showerror("读取配置失败", str(exc))
            return
        profiles = _parse_upload_profiles(str(selected_settings.get("browser_profiles", "[]") or "[]"))
        active_profile = next(
            (item for item in profiles if str(item.get("name") or "") == selected_profile_name),
            None,
        )
        if active_profile is None:
            messagebox.showerror("没有频道方案", "请先在“编辑频道上传方案”中建立并选择频道。")
            return
        profile_name = str(active_profile.get("name") or selected_profile_name)
        channel_account = selected_channel_account
        timezone_text = str(active_profile.get("youtube_schedule_timezone") or "Asia/Tokyo")
        preview_lines = []
        for index, job_id in enumerate(ids):
            main_target = scheduled_rows[index]
            if publish_main:
                preview_lines.append(f"{index + 1}. 正片 {job_id} → {main_target:%Y-%m-%d %H:%M}")
            if publish_short:
                preview_lines.append(
                    f"   Short → {main_target + timedelta(minutes=short_offset_minutes):%Y-%m-%d %H:%M}"
                )
        preview = "\n".join(preview_lines)
        ab_test_line = ab_test_confirmation_line(ab_test_enabled)
        if not messagebox.askyesno(
            "确认油管内定时发布",
            f"使用配置：{selected_configuration_name}\n频道方案：{profile_name}\n"
            f"频道账号：{channel_account}\n时区：{timezone_text}\n"
            f"{ab_test_line}\n"
            f"{preview}\n\n确认使用这个配置和频道发布定时任务吗？",
        ):
            return
        try:
            config.load_profile(selected_configuration_name)
            config.set("youtube_ab_test_enabled", ab_test_enabled)
            config.save_profile(selected_configuration_name)
            config.save()
            pr.apply_profile_to_jobs(ids, selected_configuration_name)
            self._refresh_config_form()
            if hasattr(self, "profile_var"):
                self.profile_var.set(selected_configuration_name)
        except Exception as exc:
            messagebox.showerror("套用配置失败", str(exc))
            return
        profile_name = self._switch_active_channel_schedule_mode(
            "youtube", scheduled_rows[0], selected_profile_name
        )
        if not profile_name:
            return
        if publish_main:
            publish_scheduler.remove_jobs(ids)
        rows = self._enqueue_youtube_schedule_requests(
            ids,
            scheduled_rows,
            selected_configuration_name,
            profile_name,
            timezone_text,
            publish_main,
            publish_short,
            short_offset_minutes,
            ab_test_enabled,
        )
        # Scheduling is an explicit operator request to submit these videos.
        # Resume a queue that may have been paused by a previous "stop upload"
        # action, then start its first item immediately rather than waiting for
        # the periodic queue poll.
        self._script_publish_paused = False
        self._run_youtube_schedule_queue_once()
        self._refresh_jobs()
        messagebox.showinfo(
            "油管内定时已加入队列",
            f"已加入 {len(rows)} 个定时上传任务，将按队列顺序逐个提交。",
        )

    def _finish_combined_schedule(self, ids: list[str], errors: list[str],
                                  publish_main: bool, publish_short: bool):
        self._refresh_jobs()
        if errors:
            messagebox.showerror("油管内定时需要检查", "\n".join(errors))
            return
        if publish_main and publish_short:
            message = f"已为 {len(ids)} 个任务完成正片和 Short 的 YouTube 定时预约。"
        elif publish_short:
            message = f"已为 {len(ids)} 个 Short 完成 YouTube 定时预约。"
        else:
            message = f"已为 {len(ids)} 个正片完成 YouTube 定时预约。"
        messagebox.showinfo("预约完成", message)

    def _schedule_selected_shorts_on_youtube(self):
        """Schedule each completed Short relative to its main video's Studio time."""
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择正片已经完成油管内定时的任务。")
            return
        ids.sort(key=lambda job_id: self.job_tree.index(job_id) if self.job_tree.exists(job_id) else 10**9)

        raw_offset = simpledialog.askstring(
            "Short 定时", "Short 相对正片的时间偏移（分钟）：\n-5 = 提前五分钟（默认），+5 = 推迟五分钟",
            initialvalue="-5", parent=self.root,
        )
        if raw_offset is None:
            return
        try:
            offset_minutes = int(raw_offset.strip())
        except ValueError:
            messagebox.showerror("偏移不正确", "请输入 -5 或 +5。")
            return
        if offset_minutes not in {-5, 5}:
            messagebox.showerror("偏移不正确", "目前只支持 -5（提前五分钟）或 +5（推迟五分钟）。")
            return

        entries = []
        invalid = []
        for job_id in ids:
            status = pr.load_status(job_id)
            short_video = Path(str(status.get("short_video") or pr.short_video_output_path(pr.job_dir_for(job_id))))
            scheduled_text = str(status.get("publish_scheduled_at") or "").strip()
            profile_name = str(status.get("publish_schedule_profile") or "").strip()
            configuration_name = str(status.get("publish_config_profile") or "").strip()
            try:
                main_time = datetime.strptime(scheduled_text, "%Y-%m-%dT%H:%M")
            except ValueError:
                invalid.append(f"{job_id}：没有正片的油管内定时时间")
                continue
            receipt = pr._read_json(pr.job_dir_for(job_id) / "upload_result.json", {})
            main_title = str(receipt.get("title") or "").strip() if isinstance(receipt, dict) else ""
            if status.get("worker_alive") or not short_video.exists() or short_video.stat().st_size < 100:
                invalid.append(f"{job_id}：没有已完成的 Short 视频")
            elif not profile_name or not configuration_name:
                invalid.append(f"{job_id}：缺少正片定时使用的频道配置")
            elif not main_title:
                invalid.append(f"{job_id}：没有找到正片实际上传标题")
            else:
                entries.append((job_id, main_time + timedelta(minutes=offset_minutes), profile_name, configuration_name, main_title))
        if invalid:
            messagebox.showwarning("无法创建 Short 定时", "\n".join(invalid))
            return
        too_soon = [f"{job_id}：{target:%Y-%m-%d %H:%M}" for job_id, target, *_rest in entries if target <= datetime.now() + timedelta(minutes=5)]
        if too_soon:
            messagebox.showwarning("Short 定时时间太近", "Short 的目标时间必须至少晚于当前时间 5 分钟：\n" + "\n".join(too_soon))
            return

        preview = "\n".join(
            f"{job_id}：正片 {target - timedelta(minutes=offset_minutes):%Y-%m-%d %H:%M} → Short {target:%Y-%m-%d %H:%M}"
            for job_id, target, *_rest in entries
        )
        direction = "提前" if offset_minutes < 0 else "推迟"
        if not messagebox.askyesno(
            "确认 Short 定时", f"Short 将使用与正片完全相同的上传标题。\n相对正片：{direction} 5 分钟。\n\n{preview}\n\n确认开始上传并预定吗？"
        ):
            return
        queue_entries = []
        for job_id, target, profile_name, configuration_name, _main_title in entries:
            status = pr.load_status(job_id)
            timezone_text = str(status.get("publish_schedule_timezone") or "").strip()
            if not timezone_text:
                try:
                    _cleaned, saved_settings = config.profile_settings(configuration_name)
                    saved_profiles = _parse_upload_profiles(str(saved_settings.get("browser_profiles", "[]") or "[]"))
                    saved_profile = next(
                        (row for row in saved_profiles if str(row.get("name") or "") == profile_name),
                        None,
                    )
                    timezone_text = str(
                        (saved_profile or {}).get("youtube_schedule_timezone")
                        or saved_settings.get("youtube_schedule_timezone")
                        or "Asia/Tokyo"
                    )
                except Exception as exc:
                    messagebox.showerror("读取配置失败", f"无法读取 {configuration_name} 的时区：\n{exc}")
                    return
            queue_entries.append({
                "job_id": job_id,
                "configuration_name": configuration_name,
                "profile_name": profile_name,
                "scheduled_at": (target - timedelta(minutes=offset_minutes)).strftime("%Y-%m-%dT%H:%M"),
                "timezone": timezone_text,
                "publish_main": False,
                "publish_short": True,
                "short_offset_minutes": offset_minutes,
                "ab_test_enabled": False,
            })
        rows = youtube_schedule_queue.enqueue(queue_entries)
        for job_id, target, _profile_name, _configuration_name, _main_title in entries:
            pr.write_status(
                pr.job_dir_for(job_id),
                short_scheduled_at=target.strftime("%Y-%m-%dT%H:%M"),
                short_schedule_state="queued",
                short_upload_error="",
            )
        self._refresh_jobs()
        messagebox.showinfo(
            "Short 已加入油管内定时队列",
            f"已加入 {len(rows)} 个 Short 定时任务，将按队列顺序逐个提交。",
        )

    def _resolve_selected_youtube_schedule_review(self) -> None:
        """Let the operator explicitly resolve a crash-interrupted Studio submission."""
        selected_ids = set(self._selected_job_ids())
        review_items = [
            item for item in youtube_schedule_queue.load_items()
            if str(item.get("state") or "") == "needs_review"
            and str(item.get("job_id") or "") in selected_ids
        ]
        if not review_items:
            messagebox.showwarning("没有待检查项", "选中的任务没有需要检查的油管内定时提交。")
            return
        completed = messagebox.askyesnocancel(
            "处理油管内定时待检查项",
            "请先在 YouTube Studio 检查每个任务对应的视频。\n\n"
            "选择“是”：Studio 中所有需要提交的视频都已预约，标记完成并继续后续队列。\n"
            "选择“否”：Studio 中尚未完成，下一步可选择重新排队或跳过。\n"
            "选择“取消”：不作修改。",
            icon=messagebox.WARNING,
        )
        if completed is None:
            return
        if completed:
            for item in review_items:
                entry_id = str(item.get("id") or "")
                job_id = str(item.get("job_id") or "")
                youtube_schedule_queue.update_item(entry_id, state="scheduled", last_error="")
                updates = {}
                if bool(item.get("publish_main")):
                    updates.update({"publish_schedule_state": "scheduled", "publish_schedule_error": ""})
                if bool(item.get("publish_short")):
                    updates.update({"short_schedule_state": "scheduled", "short_upload_error": ""})
                if updates:
                    pr.write_status(pr.job_dir_for(job_id), **updates)
            message = "已标记为完成，后续油管内定时队列会继续提交。"
        else:
            retry = messagebox.askyesno(
                "未完成的 Studio 提交",
                "确认 Studio 中没有对应的未完成预约吗？\n\n"
                "选择“是”：重新排队，稍后重新提交。\n"
                "选择“否”：跳过这些队列项，不会自动上传。",
                icon=messagebox.WARNING,
            )
            target_state = "queued" if retry else "cancelled"
            for item in review_items:
                entry_id = str(item.get("id") or "")
                job_id = str(item.get("job_id") or "")
                youtube_schedule_queue.update_item(entry_id, state=target_state, last_error="")
                updates = {}
                if bool(item.get("publish_main")) and not bool(item.get("main_scheduled")):
                    updates.update({"publish_schedule_state": target_state, "publish_schedule_error": ""})
                if bool(item.get("publish_short")) and not bool(item.get("short_scheduled")):
                    updates.update({"short_schedule_state": target_state, "short_upload_error": ""})
                if updates:
                    pr.write_status(pr.job_dir_for(job_id), **updates)
            message = (
                "已重新加入油管内定时队列。"
                if retry else "已跳过这些油管内定时队列项。"
            )
        self._refresh_jobs()
        messagebox.showinfo("油管内定时待检查项已处理", message)

    def _schedule_selected_jobs_in_script(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择一个或多个任务。")
            return
        ids.sort(key=lambda job_id: self.job_tree.index(job_id) if self.job_tree.exists(job_id) else 10**9)
        if not self._confirm_reschedule_jobs(ids):
            return
        schedule_choice = self._ask_batch_schedule_datetimes("脚本内定时任务", ids, "script")
        if not schedule_choice:
            return
        (
            scheduled_rows, selected_configuration_name, selected_profile_name,
            selected_channel_account, ids, _primary_page, _publish_together,
            _short_offset_minutes, _ab_test_enabled,
        ) = schedule_choice
        try:
            _cleaned, selected_settings = config.profile_settings(selected_configuration_name)
        except Exception as exc:
            messagebox.showerror("读取配置失败", str(exc))
            return
        profiles = _parse_upload_profiles(str(selected_settings.get("browser_profiles", "[]") or "[]"))
        active_profile = next(
            (item for item in profiles if str(item.get("name") or "") == selected_profile_name),
            None,
        )
        if active_profile is None:
            messagebox.showerror("没有频道方案", "请先在“编辑频道上传方案”中建立并选择频道。")
            return
        profile_name = str(active_profile.get("name") or selected_profile_name)
        channel_account = selected_channel_account
        timezone_text = str(active_profile.get("script_schedule_timezone") or "Asia/Tokyo")
        preview = "\n".join(
            f"{index + 1}. {job_id} → {scheduled_rows[index].strftime('%Y-%m-%d %H:%M')}"
            for index, job_id in enumerate(ids)
        )
        if not messagebox.askyesno(
            "确认脚本内定时",
            f"使用配置：{selected_configuration_name}\n频道方案：{profile_name}\n"
            f"频道账号：{channel_account}\n时区：{timezone_text}\n\n"
            f"{preview}\n\n到达各自时间后，脚本才会上传对应视频。"
            "确认使用这个配置和频道创建定时任务吗？",
        ):
            return
        try:
            pr.apply_profile_to_jobs(ids, selected_configuration_name)
            config.load_profile(selected_configuration_name)
            config.save_profile(selected_configuration_name)
            config.save()
            self._refresh_config_form()
            if hasattr(self, "profile_var"):
                self.profile_var.set(selected_configuration_name)
        except Exception as exc:
            messagebox.showerror("套用配置失败", str(exc))
            return
        profile_name = self._switch_active_channel_schedule_mode(
            "script", scheduled_rows[0], selected_profile_name
        )
        if not profile_name:
            return
        statuses = {job_id: pr.load_status(job_id) for job_id in ids}
        publish_scheduler.set_manual_schedule(
            profile_name,
            list(zip(ids, scheduled_rows)),
            statuses,
        )
        for job_id, target in zip(ids, scheduled_rows):
            pr.write_status(
                pr.job_dir_for(job_id),
                publish_schedule_mode="script",
                publish_scheduled_at=target.strftime("%Y-%m-%dT%H:%M"),
                publish_schedule_profile=profile_name,
                publish_config_profile=selected_configuration_name,
                publish_schedule_state="pending",
                publish_schedule_error="",
            )
        self._refresh_jobs()
        messagebox.showinfo(
            "脚本内定时已保存",
            f"已为 {len(ids)} 个任务保存独立发布时间。软件需要保持运行，Mac 不能进入深度睡眠。",
        )

    def _upload_selected_completed_jobs(self, schedule_test: bool = False):
        """Upload selected completed videos now.

        This is deliberately an immediate-upload action.  Scheduling has its
        own explicit task-list actions, so a channel's saved scheduling mode
        must never turn this button into a hidden schedule test or require a
        future timestamp.
        """
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在任务队列中选择已完成的视频。")
            return
        invalid = [job_id for job_id in ids if pr.load_status(job_id).get("worker_alive")]
        if invalid:
            messagebox.showwarning("任务仍在制作", "请等待选中的任务全部制作完成后再上传。")
            return
        try:
            self._apply_config_form(save_profile=False)
        except Exception as exc:
            messagebox.showerror("上传失败", f"无法保存上传设置：\n{exc}")
            return

        # ``schedule_test`` is retained for compatibility with older menu
        # bindings, but this action has one unambiguous meaning: upload now.
        schedule_enabled = False
        confirm_text = (
            f"将立即上传选中的 {len(ids)} 个已完成视频，不会重新制作视频。\n\n"
            "公开视频范围仍按当前频道方案执行。需要定时发布，请使用任务列表中的“油管内定时”或“脚本内定时”。\n\n"
            "继续吗？"
        )
        confirm_title = "立即上传选中成片"
        if not messagebox.askyesno(confirm_title, confirm_text):
            return

        def worker():
            errors = []
            upload_generation = self._upload_stop_generation
            for job_id in ids:
                if self._upload_batch_should_stop(upload_generation):
                    break
                upload_job = browser_upload._Job()
                self._active_browser_upload_jobs[job_id] = upload_job
                try:
                    pr.upload_completed_job(
                        job_id,
                        on_log=lambda message, jid=job_id: pr.append_log(pr.job_dir_for(jid), message),
                        schedule_enabled_override=False,
                        browser_upload_job=upload_job,
                    )
                    if upload_job.is_cancelled():
                        raise RuntimeError("用户停止了上传")
                except Exception as exc:
                    errors.append(f"{job_id}: {exc}")
                finally:
                    if self._active_browser_upload_jobs.get(job_id) is upload_job:
                        self._active_browser_upload_jobs.pop(job_id, None)
                if self._upload_batch_should_stop(upload_generation):
                    break
            self.root.after(0, lambda: self._finish_manual_upload(ids, errors, scheduled=schedule_enabled))

        threading.Thread(target=worker, daemon=True).start()

    def _regenerate_selected_covers(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在任务队列中选择要重新生成封面的任务。")
            return
        running = [job_id for job_id in ids if pr.load_status(job_id).get("worker_alive")]
        if running:
            messagebox.showwarning("任务正在运行", "请先停止选中的运行中任务，再重新生成封面。")
            return
        if not messagebox.askyesno(
            "重新生成封面",
            f"将使用当前封面设置，重新生成选中的 {len(ids)} 个任务封面。\n\n"
            "原封面会被替换；配音、剧情图、字幕和成片不会重新生成。继续吗？",
        ):
            return
        try:
            self._apply_config_form(save_profile=False)
        except Exception as exc:
            messagebox.showerror("重新生成封面失败", f"无法保存当前封面设置：\n{exc}")
            return

        def worker():
            errors = []
            completed = []
            for job_id in ids:
                try:
                    pr.regenerate_job_cover(
                        job_id,
                        on_log=lambda message, jid=job_id: pr.append_log(pr.job_dir_for(jid), message),
                    )
                    completed.append(job_id)
                except Exception as exc:
                    errors.append(f"{job_id}: {redact_secret_text(exc)}")
            self.root.after(0, lambda: self._finish_cover_regeneration(completed, errors))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_cover_regeneration(self, completed: list[str], errors: list[str]):
        self._refresh_jobs()
        if errors:
            summary = f"已完成 {len(completed)} 个，失败 {len(errors)} 个。\n\n" + "\n".join(errors)
            messagebox.showerror("部分封面生成失败", summary)
        else:
            messagebox.showinfo("封面生成完成", f"已重新生成 {len(completed)} 个选中任务的封面。")

    def _regenerate_selected_shorts(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在任务队列中选择要生成Short的任务。")
            return
        running = [job_id for job_id in ids if pr.load_status(job_id).get("worker_alive")]
        if running:
            messagebox.showwarning("任务正在运行", "请先停止选中的运行中任务，再重新生成Short。")
            return
        if not messagebox.askyesno(
            "重新生成Short",
            f"将使用当前Short设置，为选中的 {len(ids)} 个任务生成或替换 shorts/“正片标题缩略_shorts”.mp4。\n\n"
            "主视频、封面和上传结果不会改变。独立制作模式可能调用文本、TTS和图片接口。继续吗？",
        ):
            return
        try:
            self._apply_config_form(save_profile=False)
        except Exception as exc:
            messagebox.showerror("重新生成Short失败", f"无法保存当前Short设置：\n{exc}")
            return

        def worker():
            errors = []
            completed = []
            for job_id in ids:
                try:
                    pr.regenerate_job_short(
                        job_id,
                        on_log=lambda message, jid=job_id: pr.append_log(pr.job_dir_for(jid), message),
                    )
                    completed.append(job_id)
                except Exception as exc:
                    errors.append(f"{job_id}: {redact_secret_text(exc)}")
            self.root.after(0, lambda: self._finish_short_regeneration(completed, errors))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_short_regeneration(self, completed: list[str], errors: list[str]):
        self._refresh_jobs()
        if errors:
            summary = f"已完成 {len(completed)} 个，失败 {len(errors)} 个。\n\n" + "\n".join(errors)
            messagebox.showerror("部分Short生成失败", summary)
        else:
            messagebox.showinfo("Short生成完成", f"已为 {len(completed)} 个选中任务生成Short视频。")

    @staticmethod
    def _marketing_regeneration_message(contract: dict[str, int]) -> str:
        return (
            "将使用当前设置，为选中的 {count} 个任务重新生成 "
            f"{contract['title_count']} 个标题、{contract['synopsis_count']} 个概梗和 "
            f"{contract['tag_min_count']}–{contract['tag_max_count']} 个内容标签。"
        )

    def _regenerate_selected_marketing(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择要重新生成标题概梗的任务。")
            return
        running = [job_id for job_id in ids if pr.load_status(job_id).get("worker_alive")]
        if running:
            messagebox.showwarning("任务正在运行", "请先停止选中的运行中任务，再重新生成标题概梗。")
            return
        if not messagebox.askyesno(
            "重新生成标题概梗",
            self._marketing_regeneration_message(marketing_contract(config.as_dict())).format(count=len(ids)) + "\n\n"
            "封面、配音、剧情图、字幕和成片均不会改变；下次上传会从新标题中重新选择。继续吗？",
        ):
            return
        try:
            self._apply_config_form(save_profile=False)
        except Exception as exc:
            messagebox.showerror("重新生成标题概梗失败", f"无法保存当前设置：\n{exc}")
            return

        def worker():
            errors = []
            completed = []
            for job_id in ids:
                try:
                    pr.regenerate_job_marketing(
                        job_id,
                        on_log=lambda message, jid=job_id: pr.append_log(pr.job_dir_for(jid), message),
                    )
                    completed.append(job_id)
                except Exception as exc:
                    errors.append(f"{job_id}: {redact_secret_text(exc)}")
            self.root.after(0, lambda: self._finish_marketing_regeneration(completed, errors))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_marketing_regeneration(self, completed: list[str], errors: list[str]):
        self._refresh_jobs()
        if errors:
            summary = f"已完成 {len(completed)} 个，失败 {len(errors)} 个。\n\n" + "\n".join(errors)
            messagebox.showerror("部分标题概梗生成失败", summary)
        else:
            messagebox.showinfo("标题概梗生成完成", f"已重新生成 {len(completed)} 个任务的标题、概梗和标签。")

    def _finish_manual_upload(self, ids: list[str], errors: list[str], *, scheduled: bool = False):
        self._refresh_jobs()
        if errors:
            title = "定时发布需要检查" if scheduled else "部分上传失败"
            messagebox.showerror(title, "\n".join(errors))
        else:
            if scheduled:
                messagebox.showinfo("预约完成", "视频已经上传，并完成 YouTube 定时发布预约。")
            else:
                messagebox.showinfo("上传完成", f"已上传 {len(ids)} 个选中任务。")

    def _enqueue_selected_jobs(self):
        """Put selected idle jobs into the durable auto-start queue.

        Unlike "启动选中", this never launches a worker immediately.  A
        finishing worker picks queued jobs up when capacity becomes available.
        """
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择要加入排队序列的任务。")
            return
        queued = []
        skipped = []
        for job_id in ids:
            status = pr.load_status(job_id)
            if status.get("worker_alive"):
                skipped.append(job_id)
                continue
            if not str(status.get("input") or "").strip():
                skipped.append(job_id)
                continue
            pr.clear_worker_pid(job_id)
            pr.write_status(
                pr.job_dir_for(job_id),
                job_id=job_id,
                stage="queued",
                progress=0.0,
                worker_pid=None,
                error="",
                queued_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            )
            pr.append_log(pr.job_dir_for(job_id), "queued by '加入排队序列'")
            queued.append(job_id)
        self._refresh_jobs()
        if queued:
            messagebox.showinfo(
                "已加入排队序列",
                f"已加入 {len(queued)} 个任务。当前制作任务结束并有空位后，会自动启动。"
                + (f"\n\n未加入 {len(skipped)} 个任务（正在运行或缺少输入）。" if skipped else ""),
            )
        elif skipped:
            messagebox.showwarning("未加入排队序列", "所选任务正在运行，或缺少输入内容。")

    def _compose_selected(self):
        for job_id in self._selected_job_ids():
            status = pr.load_status(job_id)
            if status.get("worker_alive"):
                messagebox.showwarning("任务正在运行", f"{job_id} 正在运行，请先停止后再仅重试合成。")
                continue
            fallback = pr.image_fallback_info(job_id)
            tts = pr.tts_completion_info(job_id)
            input_text = status.get("input", "")
            if not tts.get("complete"):
                if not fallback.get("needs_fallback"):
                    messagebox.showwarning("配音尚未完成", "仅重试合成需要完整配音。请用“启动选中”补完 TTS 后再合成。")
                    continue
                answer = messagebox.askyesnocancel(
                    "配音未完成：补完后继续合成",
                    f"配音尚未完成；已保存 {fallback.get('available_images', 0)}/{fallback.get('total_images', 0)} 张图片。\n\n"
                    "选择“是”：先补完 TTS，再循环使用已有图片完成合成。\n"
                    "选择“否”：先补完 TTS，后续固定使用最后一张已有图片。\n"
                    "选择“取消”：不继续。\n\n"
                    "补 TTS 时不会重新调用图片 API。",
                )
                if answer is None:
                    continue
                try:
                    pr.set_image_fallback_selection(job_id, "cycle" if answer else "hold_last")
                    pr.start_worker(input_text, job_id=job_id, resume=True)
                except Exception as exc:
                    messagebox.showerror("补完 TTS 并继续合成失败", str(exc))
                continue
            if fallback.get("needs_fallback") and not self._choose_image_fallback(job_id, fallback):
                continue
            try:
                pr.start_worker(input_text, job_id=job_id, resume=True, compose_only=True)
            except Exception as exc:
                messagebox.showerror("仅重试合成失败", str(exc))
        self._refresh_jobs()

    def _start_all_pending(self):
        try:
            # Save once before dispatching the batch.  The workers then retain
            # this configuration in their normal per-job snapshots.
            pending = [
                str(row.get("job_id") or "")
                for row in pr.list_jobs(limit=10000)
                if str(row.get("stage") or "") in {"pending", "queued", "stopped", "preprocessed"}
            ]
            if not self._bind_unassigned_jobs_before_start(pending):
                return
            self._apply_config_form(save_profile=False)
            queued, started = pr.queue_all_pending_jobs()
        except Exception as exc:
            messagebox.showerror("启动全部待处理失败", str(exc))
            return
        self._refresh_jobs()
        if queued:
            waiting = len(queued) - len(started)
            messagebox.showinfo(
                "已加入任务队列",
                f"已安排 {len(queued)} 个待处理任务。"
                + (f"其中 {len(started)} 个已启动，剩余 {waiting} 个会在前面的任务结束后自动继续。" if waiting else "已全部启动。"),
            )
        else:
            messagebox.showinfo("没有待处理任务", "没有可启动的待处理任务。")

    def _start_job(self, job_id: str, selected_job_ids: list[str] | None = None):
        st = pr.load_status(job_id)
        if st.get("worker_alive"):
            return
        info = pr.series_start_choice_info(job_id, selected_job_ids or [job_id])
        if info:
            answer = messagebox.askyesnocancel(
                "检测到系列动画",
                f"检测到《{info['series_title']}》共有 {info['total']} 个分段任务，"
                f"当前只启动第 {info['episode']} 个。\n\n"
                "选择“是”：按系列方式制作。如果系列名尚未建立，就由当前这一集生成并保存共享小说名；"
                "随后立即制作本集标题和封面，不等待其他分段。\n\n"
                "选择“否”：本次按单条视频制作，立即生成普通标题和封面。\n\n"
                "选择“取消”：不启动这个任务。",
            )
            if answer is None:
                return
            pr.set_job_series_animation_mode(job_id, "series" if answer else "single")
            st = pr.load_status(job_id)
        try:
            self._apply_config_form(save_profile=False)
        except Exception as exc:
            messagebox.showerror("启动失败", f"无法应用当前配置方案：\n{exc}")
            return
        dictionary_path = self.pronunciation_dictionary_var.get().strip()
        if dictionary_path:
            try:
                resolved = self._inspect_pronunciation_dictionary_with_choices(dictionary_path)
                if resolved is None:
                    return
                dictionary_info, choices = resolved
                attached_hash = str(st.get("pronunciation_dictionary_hash") or "")
                internal_dictionary = pr.job_dir_for(job_id) / pr.TTS_PRONUNCIATION_DICTIONARY
                if attached_hash != str(dictionary_info["hash"]) or not internal_dictionary.exists():
                    pr.attach_pronunciation_dictionary(
                        job_id,
                        dictionary_path,
                        conflict_choices=choices or None,
                    )
                    st = pr.load_status(job_id)
            except Exception as exc:
                messagebox.showerror("启动失败", f"读音词典自动附加失败：\n{exc}")
                self._refresh_jobs()
                return
        input_text = st.get("input", "")
        if not input_text:
            messagebox.showwarning("缺少输入", f"{job_id} 没有 input")
            return
        try:
            pr.start_worker(input_text, job_id=job_id, resume=True)
        except Exception as exc:
            messagebox.showerror("启动失败", str(exc))
        self._refresh_jobs()

    def _clear_selected_media_cache(self):
        ids = self._selected_job_ids()
        if not ids:
            return
        if not messagebox.askyesno("确认清除缓存", "会删除选中任务的图片、封面和最终视频，下次启动会重新调用生图 API 和合成视频。继续吗？"):
            return
        errors = []
        for job_id in ids:
            try:
                pr.clear_job_media_cache(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        if errors:
            messagebox.showerror("清除失败", "\n".join(errors))

    def _prepare_selected_jobs_for_preliminary_scoring(self):
        """Create compact, non-resumable preliminary-scoring packages."""
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择一个或多个任务，再进入预备分模式。")
            return
        running = [job_id for job_id in ids if pr.is_worker_running(job_id)]
        message = (
            f"将把 {len(ids)} 个任务整理为预备分包，不保留任何 MP4。\n\n"
            "保留原文、正片音频、图片/封面留档、Short 非视频资料，以及正文分段、故事背景和人物设定 JSON。\n"
            "以后可从“导入文件 / 文件夹”选择该预备分包，快速恢复脚本数据；标题、配图和视频会重新制作。"
        )
        if running:
            message += f"\n\n其中 {len(running)} 个任务正在运行，会先停止它们。"
        if not messagebox.askyesno("确认进入预备分模式", message):
            return
        errors = []
        prepared = 0
        for job_id in ids:
            try:
                if pr.is_worker_running(job_id):
                    pr.stop_job(job_id)
                pr.prepare_job_for_preliminary_scoring(job_id)
                prepared += 1
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._selected_job = ""
        self._refresh_jobs()
        if errors:
            messagebox.showerror("预备分模式未完全完成", "\n".join(errors))
        elif prepared:
            messagebox.showinfo("已进入预备分模式", f"已整理 {prepared} 个任务。")

    def _retry_all(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先选择要全部重试的任务。")
            return
        message = (
            "将从头重新执行选中的任务，包括文本处理、分镜、全部配图、封面、配音、字幕和视频合成。\n\n"
            "旧图片和旧配音会被删除，并重新调用相关 AI 接口；旧成片会一直保留，只有新成片合成并验证成功后才会被覆盖。\n"
            "原始输入文件、手动读音词典和导入的 MP3 会保留。\n"
            "本次会使用界面当前显示的配置。继续吗？"
        )
        if not messagebox.askyesno("全部重试（重新生图）", message):
            return
        if not self._stop_jobs_for_tts_operation(ids, "全部重试"):
            return
        errors = []
        for job_id in ids:
            try:
                # Save/apply the visible profile before removing the old
                # per-job snapshot. _start_job then freezes these settings.
                self._apply_config_form(save_profile=False)
                pr.reset_full_job(job_id)
                self._start_job(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        if errors:
            messagebox.showerror("全部重试失败", "\n".join(errors))
        else:
            messagebox.showinfo("已开始全部重试", f"已从头启动 {len(ids)} 个任务，将重新生成全部图片和成片。")

    def _retry_from_clean_reuse_images(self):
        ids = self._selected_job_ids()
        if not ids:
            return
        message = (
            "会从洗稿、朗读净化和切片重新开始，并重做全部配音、字幕和成片。\n"
            "已有图片会被复用，不会调用任何生图 API；新音频会按现有图片数量平均分配画面时长。\n"
            "旧成片会一直保留，只有新成片合成并验证成功后才会被覆盖。继续吗？"
        )
        if not messagebox.askyesno("重试（生图除外）", message):
            return
        if not self._stop_jobs_for_tts_operation(ids, "重试（生图除外）"):
            return
        errors = []
        for job_id in ids:
            try:
                pr.reset_from_clean_reuse_images(job_id)
                self._start_job(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        if errors:
            messagebox.showerror("重试失败", "\n".join(errors))

    def _stop_jobs_for_tts_operation(self, ids: list[str], action: str) -> bool:
        running = [job_id for job_id in ids if pr.load_status(job_id).get("worker_alive")]
        if not running:
            return True
        if not messagebox.askyesno("需要先停止任务", f"{action} 需要先停止 {len(running)} 个正在运行的任务。已生成的中间文件会保留。继续吗？"):
            return False
        errors = []
        for job_id in running:
            try:
                pr.stop_job(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        if errors:
            self._refresh_jobs()
            self._update_log()
            messagebox.showerror("停止失败", "\n".join(errors))
            return False
        return True

    def _parse_tts_indices(self, raw: str) -> list[int] | None:
        text = str(raw or "").strip()
        if not text:
            return None
        values: list[int] = []
        for token in re.split(r"[\s,，、]+", text):
            token = token.strip().lower()
            if not token:
                continue
            token = token[3:] if token.startswith("seg") else token
            try:
                index = int(token)
            except Exception as exc:
                raise ValueError(f"无法识别段编号: {token}") from exc
            if index < 0:
                raise ValueError(f"段编号不能小于 0: {index}")
            values.append(index)
        return sorted(set(values))

    def _retry_tts_segments(self):
        ids = self._selected_job_ids()
        if not ids:
            return
        raw = simpledialog.askstring("重试TTS段", "输入段编号，如 0 或 0,3,7；留空则重试失败/卡住/波形异常段。", parent=self.root)
        if raw is None:
            return
        try:
            indices = self._parse_tts_indices(raw)
        except Exception as exc:
            messagebox.showerror("段编号错误", str(exc))
            return
        if indices is not None and len(ids) > 1:
            messagebox.showwarning("只能选择一个任务", "指定段编号重试时，请只选择一个任务。")
            return
        if not self._stop_jobs_for_tts_operation(ids, "重试 TTS 段"):
            return
        errors = []
        total = 0
        for job_id in ids:
            try:
                result = pr.reset_tts_segments(job_id, indices=indices)
                total += int(result.get("changed") or 0)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        self._update_log()
        if errors:
            messagebox.showerror("TTS 重试处理失败", "\n".join(errors))
        else:
            for job_id in ids:
                self._start_job(job_id)
            messagebox.showinfo("已重置 TTS 段", f"已重置 {total} 个 TTS 段，并已重新启动任务继续合成真实音频。")

    def _choose_tts_redo_mode(self) -> str | None:
        """Offer the two deliberately different full-TTS actions."""
        dialog = tk.Toplevel(self.root)
        dialog.title("重做 TTS")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        choice: list[str | None] = [None]
        body = ttk.Frame(dialog, padding=18)
        body.grid(sticky="nsew")
        ttk.Label(body, text="请选择配音处理方式", font=(UI_FONT, UI_HEADING_FONT_SIZE, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(
            body,
            text=(
                "全段修复：只补未完成、失败或异常的段。\n"
                "重做 TTS：重做全部配音；保留现有图片和封面，只重新合成视频。\n"
                "两种方式都会保留旧成片，直到新成片成功后再覆盖。"
            ),
            justify=tk.LEFT,
            wraplength=420,
        ).grid(row=1, column=0, columnspan=2, pady=(10, 16), sticky="w")

        def pick(value: str | None):
            choice[0] = value
            dialog.destroy()

        ttk.Button(body, text="全段修复", command=lambda: pick("repair")).grid(row=2, column=0, padx=(0, 8), sticky="ew")
        ttk.Button(body, text="重做 TTS", command=lambda: pick("redo")).grid(row=2, column=1, sticky="ew")
        ttk.Button(body, text="取消", command=lambda: pick(None)).grid(row=3, column=0, columnspan=2, pady=(10, 0))
        dialog.protocol("WM_DELETE_WINDOW", lambda: pick(None))
        self.root.wait_window(dialog)
        return choice[0]

    def _redo_tts(self):
        ids = self._selected_job_ids()
        if not ids:
            return
        mode = self._choose_tts_redo_mode()
        if mode is None:
            return
        if mode == "repair":
            self._retry_stalled_tts_segments()
            return
        if not self._stop_jobs_for_tts_operation(ids, "重做 TTS"):
            return
        # A job normally keeps the settings snapshot created on its first
        # launch.  Full TTS redo is an explicit operator request to replace
        # narration, so first pin the currently visible profile (including the
        # newly selected numbered voice) to the chosen job(s).
        try:
            profile_name = self._apply_config_form(save_profile=True)
            pr.apply_profile_to_jobs(ids, profile_name)
        except Exception as exc:
            messagebox.showerror("重做 TTS 失败", f"无法把当前音色方案套用到任务：\n{exc}")
            return
        errors = []
        total = 0
        for job_id in ids:
            try:
                result = pr.redo_all_tts_reuse_images(job_id)
                total += int(result.get("changed") or 0)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        self._update_log()
        if errors:
            messagebox.showerror("重做 TTS 失败", "\n".join(errors))
            return
        for job_id in ids:
            self._start_job(job_id)
        messagebox.showinfo(
            "已开始重做 TTS",
            f"已套用当前方案并重置 {total} 个配音段。现有图片与封面将被保留，不会调用生图接口；完成后会自动重新合成视频。",
        )

    def _retry_stalled_tts_segments(self):
        ids = self._selected_job_ids()
        if not ids:
            return
        if not messagebox.askyesno("TTS 重试推进", "会重置未完成/失败/波形异常的 TTS 段，清掉受音频时长影响的合成缓存，并重新启动任务继续重试。继续吗？"):
            return
        if not self._stop_jobs_for_tts_operation(ids, "TTS 重试推进"):
            return
        errors = []
        total = 0
        for job_id in ids:
            try:
                result = pr.reset_tts_unfinished_segments(job_id)
                total += int(result.get("changed") or 0)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        self._update_log()
        if errors:
            messagebox.showerror("TTS 重试推进失败", "\n".join(errors))
        else:
            for job_id in ids:
                self._start_job(job_id)
            messagebox.showinfo("已处理 TTS 卡段", f"已重置 {total} 个 TTS 段，并已重新启动任务继续生成真实音频。")

    def _stop_selected_jobs(self):
        ids = self._selected_job_ids()
        if not ids:
            return
        active_stages = {"queued", "worker_starting", "starting", "scrape", "clean", "api_preprocessing", "tts", "images_prefetch", "pacing", "images", "image_decision", "cover", "compose", "upload", "stopping"}
        running = [
            job_id for job_id in ids
            if (status := pr.load_status(job_id)).get("worker_alive") or status.get("stage") in active_stages
        ]
        browser_upload_ids = [job_id for job_id in ids if job_id in self._active_browser_upload_jobs]
        if not running and not browser_upload_ids:
            messagebox.showinfo("无需停止", "选中的任务没有正在运行的 worker。")
            return
        total = len(set(running) | set(browser_upload_ids))
        detail = f"将强制停止 {total} 个选中的活动任务"
        if browser_upload_ids:
            detail += f"，其中 {len(browser_upload_ids)} 个正在浏览器上传"
        detail += "。已生成的中间文件会保留，可之后续跑。继续吗？"
        if not messagebox.askyesno("确认停止任务", detail):
            return
        errors = []
        for job_id in browser_upload_ids:
            self._active_browser_upload_jobs[job_id].cancelled = True
        for job_id in running:
            try:
                pr.stop_job(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        self._update_log()
        if errors:
            messagebox.showerror("停止失败", "\n".join(errors))

    def _stop_jobs(self):
        """Stop selected jobs, or all active jobs when nothing is selected."""
        if self._selected_job_ids():
            self._stop_selected_jobs()
        else:
            self._stop_all_jobs()

    def _cancel_selected_youtube_schedules(self):
        """Cancel selected items that have not yet been uploaded to Studio.

        This deliberately only cancels queued/review-needed submissions.  A
        completed Studio reservation has already created a YouTube video and
        must not be represented as safely cancellable by this local queue.
        """
        selected_ids = set(self._selected_job_ids())
        if not selected_ids:
            messagebox.showwarning("没有选择任务", "请先选择要取消预约的任务。")
            return

        cancellable = [
            item for item in youtube_schedule_queue.load_items()
            if str(item.get("job_id") or "") in selected_ids
            and str(item.get("state") or "").strip().lower() in {"queued", "needs_review"}
        ]
        if not cancellable:
            messagebox.showinfo(
                "没有可取消的预约",
                "选中的任务没有尚未上传的预约队列项。\n"
                "已经显示“已上传”的视频不会在这里删除或撤销。",
            )
            return

        job_count = len({str(item.get("job_id") or "") for item in cancellable})
        if not messagebox.askyesno(
            "确认取消预约",
            f"将取消 {job_count} 个任务尚未上传的预约队列项。\n\n"
            "这些任务会显示“未预约”，之后不会自动上传；已上传的视频不会受影响。继续吗？",
            icon=messagebox.WARNING,
        ):
            return

        cancelled_targets: dict[str, dict[str, bool]] = {}
        errors = []
        for item in cancellable:
            job_id = str(item.get("job_id") or "")
            try:
                youtube_schedule_queue.update_item(str(item.get("id") or ""), state="cancelled", last_error="")
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
                continue
            targets = cancelled_targets.setdefault(job_id, {"main": False, "short": False})
            if bool(item.get("publish_main")) and not bool(item.get("main_scheduled")):
                targets["main"] = True
            if bool(item.get("publish_short")) and not bool(item.get("short_scheduled")):
                targets["short"] = True

        for job_id, targets in cancelled_targets.items():
            updates = {}
            if targets["main"]:
                updates.update({"publish_schedule_state": "cancelled", "publish_schedule_error": ""})
            if targets["short"]:
                updates.update({"short_schedule_state": "cancelled", "short_upload_error": ""})
            if updates:
                pr.write_status(pr.job_dir_for(job_id), **updates)

        self._refresh_jobs(force=True)
        if errors:
            messagebox.showerror("部分预约未取消", "\n".join(errors))
        else:
            messagebox.showinfo("已取消预约", f"已取消 {len(cancellable)} 个尚未上传的预约队列项。")

    def _upload_batch_should_stop(self, upload_generation: int) -> bool:
        return upload_generation != self._upload_stop_generation

    def _stop_all_uploads(self):
        """Stop uploads without interrupting TTS, images, composition, or other production work."""
        pipeline_uploads = []
        for row in pr.list_jobs(limit=10000):
            job_id = str(row.get("job_id") or "")
            if not job_id:
                continue
            status = pr.load_status(job_id)
            if status.get("worker_alive") and status.get("stage") == "upload":
                pipeline_uploads.append(job_id)

        browser_uploads = list(self._active_browser_upload_jobs.values())
        youtube_schedule_submission_running = bool(
            getattr(self, "_youtube_schedule_submission_running", False)
        )
        if (
            not pipeline_uploads
            and not browser_uploads
            and not self._script_upload_running
            and not youtube_schedule_submission_running
        ):
            messagebox.showinfo("无需停止", "当前没有正在执行的上传任务。")
            return

        total = len(pipeline_uploads) + len(browser_uploads)
        detail = f"将停止当前全部上传任务（共 {total} 个）"
        if self._script_upload_running:
            detail += "，并暂停本次运行中的脚本内定时上传队列"
        if youtube_schedule_submission_running:
            detail += "，并暂停本次运行中的油管内定时提交队列"
        detail += "。配音、出图、合成等制作任务不会停止。继续吗？"
        if not messagebox.askyesno("确认停止上传", detail):
            return

        self._upload_stop_generation += 1
        self._script_publish_paused = True
        for upload_job in browser_uploads:
            upload_job.cancelled = True

        errors = []
        for job_id in pipeline_uploads:
            try:
                pr.stop_job(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")

        self._refresh_jobs()
        self._update_log()
        if errors:
            messagebox.showerror("部分上传停止失败", "\n".join(errors))
        else:
            messagebox.showinfo("已停止上传", f"已请求停止 {total} 个上传任务；其他制作任务继续运行。")

    def _stop_all_jobs(self):
        """Stop every active worker, including jobs currently in the upload stage."""
        active_stages = {
            "queued", "worker_starting", "starting", "scrape", "clean", "tts",
            "images_prefetch", "pacing", "images", "image_decision", "cover",
            "compose", "upload", "stopping", "api_preprocessing",
        }
        rows = pr.list_jobs(limit=10000)
        running = []
        for row in rows:
            job_id = str(row.get("job_id") or "")
            if not job_id:
                continue
            status = pr.load_status(job_id)
            if status.get("worker_alive") or status.get("stage") in active_stages:
                running.append(job_id)
        browser_upload_count = len(self._active_browser_upload_jobs)
        youtube_schedule_submission_running = bool(
            getattr(self, "_youtube_schedule_submission_running", False)
        )
        if (
            not running
            and not self._script_upload_running
            and not youtube_schedule_submission_running
            and not browser_upload_count
        ):
            messagebox.showinfo("无需停止", "当前没有正在运行或上传的任务。")
            return
        upload_count = sum(1 for job_id in running if pr.load_status(job_id).get("stage") == "upload")
        detail = f"将停止全部 {len(running)} 个活动任务"
        if upload_count:
            detail += f"，其中 {upload_count} 个正在上传"
        if self._script_upload_running:
            detail += "，并中止正在执行的脚本内定时上传"
        if youtube_schedule_submission_running:
            detail += "，并暂停正在执行的油管内定时提交"
        detail += "。已生成的中间文件会保留，可之后续跑。继续吗？"
        if not messagebox.askyesno("确认停止一切任务", detail):
            return
        errors = []
        # Browser uploads run in GUI threads rather than pipeline worker
        # processes.  They need their own cancellation token.
        self._script_publish_paused = True
        for upload_job in list(self._active_browser_upload_jobs.values()):
            upload_job.cancelled = True
        for job_id in running:
            try:
                pr.stop_job(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._refresh_jobs()
        self._update_log()
        if errors:
            messagebox.showerror("部分任务停止失败", "\n".join(errors))
        else:
            messagebox.showinfo("已停止", f"已请求停止 {len(running)} 个活动任务；本次运行的脚本内定时上传已暂停。")

    def _delete_selected_jobs(self):
        ids = self._selected_job_ids()
        if not ids:
            return
        running = [job_id for job_id in ids if pr.load_status(job_id).get("worker_alive")]
        if running:
            message = f"将删除 {len(ids)} 个任务目录，其中 {len(running)} 个正在运行，会先强制停止再删除。此操作不可恢复。继续吗？"
        else:
            message = f"将删除 {len(ids)} 个任务目录。此操作不可恢复。继续吗？"
        if not messagebox.askyesno("确认删除任务", message):
            return
        errors = []
        for job_id in ids:
            try:
                pr.delete_job(job_id, stop_running=True)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._selected_job = ""
        self._refresh_jobs()
        if errors:
            messagebox.showerror("删除失败", "\n".join(errors))

    def _delete_finished_jobs(self):
        rows = pr.list_jobs(limit=1000)
        ids = [row["job_id"] for row in rows if row.get("stage") in {"completed", "failed", "missing", "broken"} and not row.get("worker_alive")]
        if not ids:
            messagebox.showinfo("无需清理", "没有已结束任务可清理。")
            return
        if not messagebox.askyesno("确认清空", f"将删除 {len(ids)} 个已结束/失败任务目录。继续吗？"):
            return
        errors = []
        for job_id in ids:
            try:
                pr.delete_job(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._selected_job = ""
        self._refresh_jobs()
        if errors:
            messagebox.showerror("清空失败", "\n".join(errors))

    @staticmethod
    def _natural_task_key(value: str):
        return tuple(
            (0, int(part)) if part.isdigit() else (1, part.casefold())
            for part in re.split(r"(\d+)", unicodedata.normalize("NFKC", str(value or "")))
        )

    @staticmethod
    def _saved_task_source(status: dict) -> tuple[Path | None, Path | None]:
        source_text = str(status.get("source_path") or "").strip()
        directory_text = str(status.get("source_directory") or "").strip()
        source = Path(source_text).expanduser() if source_text else None
        directory = Path(directory_text).expanduser() if directory_text else (source.parent if source else None)
        return source, directory

    @staticmethod
    def _path_is_within(path: Path | None, root: Path | None) -> bool:
        if path is None or root is None:
            return False
        try:
            path.resolve(strict=False).relative_to(root.resolve(strict=False))
            return True
        except (OSError, ValueError):
            return False

    def _create_series_project_before_import(self):
        project_name = simpledialog.askstring(
            "新建系列项目",
            "请输入内部项目名称，用于在软件里查找和管理：",
            parent=self.root,
        )
        if not project_name or not project_name.strip():
            return
        shared_title = simpledialog.askstring(
            "统一小说名",
            "请输入已经起好的统一小说名。\n"
            "该名称默认锁定，AI 不会重新生成或修改：",
            initialvalue=project_name.strip(),
            parent=self.root,
        )
        if not shared_title or not shared_title.strip():
            return
        try:
            project = pr.create_novel_project(
                project_name.strip(),
                series_video_settings={
                    "shared_novel_title": shared_title.strip(),
                    "shared_novel_title_locked": True,
                    "ai_episode_title_enabled": True,
                    "ai_cover_copy_enabled": True,
                    "episode_start": 1,
                    "episode_label_style": "第{episode}集",
                    "upload_title_template": "{series_title}｜{episode_label}｜{ai_title}",
                    "cover_label_template": "{series_title}【{episode_label}】",
                },
            )
        except Exception as exc:
            messagebox.showerror("新建系列项目失败", str(exc))
            return
        self._rebuild_project_tree()
        project_id = str(project.get("project_id") or "")
        selected_iid = next(
            (
                iid for iid, value in self._project_tree_ids.items()
                if value == project_id
            ),
            "",
        )
        if selected_iid:
            self.project_tree.selection_set(selected_iid)
            self.project_tree.see(selected_iid)
        self._load_current_project_series_settings()
        messagebox.showinfo(
            "系列项目已建立",
            f"已建立《{project.get('name')}》。\n"
            f"统一小说名《{shared_title.strip()}》已锁定。\n\n"
            "现在可以点击“导入正文到此项目…”。",
        )

    def _load_current_project_series_settings(self):
        project_id = self._selected_project_filter()
        if not project_id or project_id == "__independent__":
            self.project_shared_novel_title_var.set("")
            self.project_shared_title_locked_var.set(True)
            self.project_ai_episode_title_var.set(True)
            self.project_ai_cover_copy_var.set(True)
            self.project_episode_start_var.set("1")
            self.project_episode_label_style_var.set("第{episode}集")
            self.project_upload_title_template_var.set(
                "{series_title}｜{episode_label}｜{ai_title}"
            )
            self.project_cover_label_template_var.set(
                "{series_title}【{episode_label}】"
            )
            self.project_longform_enabled_var.set(False)
            self.project_longform_min_final_chars_var.set(str(config.get("longform_default_min_final_chars", 18000)))
            self.project_longform_target_final_chars_var.set(str(config.get("longform_default_target_final_chars", 22000)))
            self.project_longform_max_final_chars_var.set(str(config.get("longform_default_max_final_chars", 88000)))
            self.project_longform_batch_count_var.set(str(config.get("longform_default_batch_episode_count", 5)))
            self.project_longform_name_memory_var.set(False)
            self.project_longform_character_lock_var.set(False)
            self.project_longform_rewrite_categories_var.set("人名")
            return
        project = pr.load_novel_project(project_id)
        settings = project.get("series_video_settings") or {}
        longform = project.get("longform") or {}
        self.project_shared_novel_title_var.set(
            str(settings.get("shared_novel_title") or project.get("name") or "")
        )
        self.project_shared_title_locked_var.set(
            bool(settings.get("shared_novel_title_locked", True))
        )
        self.project_ai_episode_title_var.set(
            bool(settings.get("ai_episode_title_enabled", True))
        )
        self.project_ai_cover_copy_var.set(
            bool(settings.get("ai_cover_copy_enabled", True))
        )
        self.project_episode_start_var.set(str(settings.get("episode_start") or 1))
        self.project_episode_label_style_var.set(
            str(settings.get("episode_label_style") or "第{episode}集")
        )
        self.project_upload_title_template_var.set(
            str(
                settings.get("upload_title_template")
                or "{series_title}｜{episode_label}｜{ai_title}"
            )
        )
        self.project_cover_label_template_var.set(
            str(
                settings.get("cover_label_template")
                or "{series_title}【{episode_label}】"
            )
        )
        self.project_longform_enabled_var.set(bool(longform.get("enabled", False)))
        self.project_longform_min_final_chars_var.set(str(longform.get("min_final_chars") or 18000))
        self.project_longform_target_final_chars_var.set(str(longform.get("target_final_chars") or 22000))
        self.project_longform_max_final_chars_var.set(str(longform.get("max_final_chars") or 88000))
        self.project_longform_batch_count_var.set(str(longform.get("batch_episode_count") or 5))
        self.project_longform_name_memory_var.set(bool(longform.get("project_name_memory_enabled", False)))
        self.project_longform_character_lock_var.set(bool(longform.get("project_character_lock_enabled", False)))
        self.project_longform_rewrite_categories_var.set("、".join(longform.get("rewrite_replacement_categories") or ["人名"]))

    def _save_current_project_series_settings(self, *, show_result: bool = True) -> dict | None:
        project_id = self._selected_project_filter()
        if not project_id or project_id == "__independent__":
            messagebox.showwarning("没有选择项目", "请先选择一个具体的小说项目。")
            return None
        shared_title = self.project_shared_novel_title_var.get().strip()
        if not shared_title:
            messagebox.showwarning("统一小说名为空", "请填写统一小说名。")
            return None
        try:
            episode_start = max(1, int(self.project_episode_start_var.get().strip() or "1"))
        except ValueError:
            messagebox.showwarning("集数起点无效", "集数起点必须填写正整数。")
            return None
        try:
            longform_minimum = max(1, int(self.project_longform_min_final_chars_var.get().strip() or "18000"))
            longform_target = max(1, int(self.project_longform_target_final_chars_var.get().strip() or "22000"))
            longform_maximum = max(1, int(self.project_longform_max_final_chars_var.get().strip() or "88000"))
            longform_count = max(1, int(self.project_longform_batch_count_var.get().strip() or "5"))
        except ValueError:
            messagebox.showwarning("长篇分集设置无效", "最少、目标、最多字数和本轮集数必须填写正整数。")
            return None
        if not (longform_minimum <= longform_target <= longform_maximum):
            messagebox.showwarning("长篇分集设置无效", "最少字数 ≤ 目标字数 ≤ 最多字数。")
            return None
        try:
            project = pr.update_novel_project_series_settings(
                project_id,
                {
                    "shared_novel_title": shared_title,
                    "shared_novel_title_locked": self.project_shared_title_locked_var.get(),
                    "ai_episode_title_enabled": self.project_ai_episode_title_var.get(),
                    "ai_cover_copy_enabled": self.project_ai_cover_copy_var.get(),
                    "episode_start": episode_start,
                    "episode_label_style": self.project_episode_label_style_var.get().strip(),
                    "upload_title_template": self.project_upload_title_template_var.get().strip(),
                    "cover_label_template": self.project_cover_label_template_var.get().strip(),
                },
            )
            project = pr.update_novel_project_longform_settings(
                project_id,
                {
                    "enabled": self.project_longform_enabled_var.get(),
                    "min_final_chars": longform_minimum,
                    "target_final_chars": longform_target,
                    "max_final_chars": longform_maximum,
                    "batch_episode_count": longform_count,
                    "project_name_memory_enabled": self.project_longform_name_memory_var.get(),
                    "project_character_lock_enabled": self.project_longform_character_lock_var.get(),
                    "rewrite_replacement_categories": self.project_longform_rewrite_categories_var.get(),
                },
            )
        except Exception as exc:
            messagebox.showerror("保存系列设置失败", str(exc))
            return None
        if show_result:
            messagebox.showinfo(
                "系列设置已保存",
                f"统一小说名：{shared_title}\n"
                + (
                    "名称已锁定，AI 不会重新生成系列名。"
                    if self.project_shared_title_locked_var.get()
                    else "名称未锁定，允许流水线生成系列短名。"
                ),
            )
        return project

    def _create_current_longform_batch(self):
        project = self._save_current_project_series_settings(show_result=False)
        if project is None:
            return
        longform = project.get("longform") or {}
        if not longform.get("enabled"):
            messagebox.showwarning("尚未开启长篇分集", "请勾选“启用按字数连续分集”并保存后再创建任务组。")
            return
        if not messagebox.askyesno(
            "确认创建本轮任务组",
            f"将从当前续作位置创建最多 {longform.get('batch_episode_count', 5)} 集。\n"
            f"每集洗稿后目标 {longform.get('target_final_chars', 22000)} 字（兜底 {longform.get('min_final_chars', 18000)}–{longform.get('max_final_chars', 88000)} 字），\n"
            "按最接近目标的完整章节分集；创建后本组会按顺序独占队列。",
            parent=self.root,
        ):
            return
        try:
            source = longform.get("source") or {}
            creator = pr.create_next_longform_book_batch if source.get("kind") == "book" else pr.create_next_longform_local_batch
            batch, job_ids, warnings = creator(str(project["project_id"]))
        except Exception as exc:
            messagebox.showerror("创建长篇任务组失败", str(exc))
            return
        self._rebuild_project_tree()
        self._refresh_jobs()
        messagebox.showinfo("长篇任务组已创建", f"已创建 {len(job_ids)} 集，批次 {batch['batch_id']}。\n请在任务队列点击“启动全部待处理任务”。" + ("\n" + "\n".join(warnings) if warnings else ""))

    def _resume_current_longform_batch(self):
        project_id = self._selected_project_filter()
        if not project_id or project_id == "__independent__":
            messagebox.showwarning("没有选择项目", "请先选择一个长篇项目。")
            return
        project = pr.load_novel_project(project_id)
        paused = next(
            (item for item in ((project.get("longform") or {}).get("batches") or []) if item.get("state") == "paused"),
            None,
        )
        if not paused:
            messagebox.showinfo("没有已暂停任务组", "当前项目没有可恢复的长篇任务组。")
            return
        if not messagebox.askyesno("恢复任务组", "将从失败/暂停的那一集继续；已完成的集不会重做。确定吗？", parent=self.root):
            return
        try:
            pr.resume_novel_project_longform_batch(project_id, str(paused["batch_id"]))
        except Exception as exc:
            messagebox.showerror("恢复失败", str(exc))
            return
        self._rebuild_project_tree()
        self._refresh_jobs()
        messagebox.showinfo("任务组已恢复", "请点击“启动全部待处理任务”从暂停位置继续。")

    def _import_into_current_project(self):
        project = self._save_current_project_series_settings(show_result=False)
        if project is None:
            return
        try:
            selected = _choose_import_files_and_folders()
        finally:
            if sys.platform == "darwin":
                self.root.after(100, self.root.focus_force)
        if not selected:
            return
        explicit_files = [path for path in selected if path.is_file()]
        folders, _nested_count = _remove_nested_import_folders(
            [path for path in selected if path.is_dir()]
        )
        discovered = list(explicit_files)
        for folder in folders:
            discovered.extend(
                path for path in folder.rglob("*")
                if path.is_file()
                and path.suffix.lower() in {".txt", ".mp3"}
                and path.name != ".novel_video_series_bible.json"
            )
        discovered = list(
            dict.fromkeys(path.resolve(strict=False) for path in discovered)
        )
        if not discovered:
            messagebox.showwarning(
                "没有可导入文件",
                "所选内容中没有找到正文 TXT、MP3 或读音词典。",
            )
            return
        self._import_files(
            discovered,
            pair_within_parent=True,
            forced_project_id=str(project.get("project_id") or ""),
        )
        self._rebuild_project_tree()

    def _rebuild_project_tree(self):
        tree = self.project_tree
        previous = self._selected_project_filter()
        tree.delete(*tree.get_children())
        self._project_tree_ids.clear()
        statuses = [
            pr.load_status(row["job_id"], include_worker=False)
            for row in pr.list_jobs(limit=10000)
        ]
        all_iid = tree.insert("", tk.END, text="全部任务", values=(len(statuses),), open=True)
        self._project_tree_ids[all_iid] = ""
        independent_count = sum(not str(status.get("project_id") or "") for status in statuses)
        independent_iid = tree.insert(
            all_iid,
            tk.END,
            text="独立任务",
            values=(independent_count,),
        )
        self._project_tree_ids[independent_iid] = "__independent__"
        selected_iid = independent_iid if previous == "__independent__" else all_iid
        for project in pr.list_novel_projects():
            project_id = str(project.get("project_id") or "")
            jobs = [
                str(value) for value in project.get("jobs") or []
                if pr.job_dir_for(str(value)).is_dir()
            ]
            iid = tree.insert(
                all_iid,
                tk.END,
                text=str(project.get("name") or project_id),
                values=(len(jobs),),
            )
            self._project_tree_ids[iid] = project_id
            for batch in ((project.get("longform") or {}).get("batches") or []):
                members = batch.get("members") or []
                completed = sum(1 for member in members if str(member.get("state") or "") == "completed")
                state_labels = {
                    "planned": "待生成",
                    "queued": "排队中",
                    "running": "制作中",
                    "paused": "已暂停",
                    "completed": "已完成",
                }
                batch_iid = tree.insert(
                    iid,
                    tk.END,
                    text=(
                        f"任务组 {str(batch.get('batch_id') or '')[-8:]}"
                        f" · {state_labels.get(str(batch.get('state') or ''), '未知')}"
                        f" · 第{batch.get('source_start', '?')}–{batch.get('source_end', '?')}章"
                    ),
                    values=(f"{completed}/{len(members)}",),
                )
                self._project_tree_ids[batch_iid] = project_id
            if previous == project_id:
                selected_iid = iid
        tree.selection_set(selected_iid)
        tree.see(selected_iid)
        self._load_current_project_series_settings()

    def _selected_project_filter(self) -> str:
        if not hasattr(self, "project_tree"):
            return ""
        selection = self.project_tree.selection()
        return self._project_tree_ids.get(str(selection[0]), "") if selection else ""

    def _on_project_selected(self, _event=None):
        if not getattr(self, "_project_tab_active", False):
            return
        self.job_tree.selection_remove(self.job_tree.selection())
        self._selected_job = ""
        self._load_current_project_series_settings()
        self._refresh_jobs()

    def _project_job_rows(self) -> list[tuple[dict, dict]]:
        rows = [
            (row, pr.load_status(row["job_id"]))
            for row in pr.list_jobs(limit=10000)
        ]
        selected = self._selected_project_filter()
        if selected == "__independent__":
            rows = [(row, status) for row, status in rows if not status.get("project_id")]
        elif selected:
            rows = [
                (row, status)
                for row, status in rows
                if str(status.get("project_id") or "") == selected
            ]
            rows.sort(
                key=lambda item: (
                    int(item[1].get("project_episode") or 10**9),
                    self._natural_task_key(item[0].get("title") or item[0]["job_id"]),
                )
            )
        return rows

    def _remove_selected_jobs_from_project(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在下方任务队列中选择要移出项目的任务。")
            return
        attached = [
            job_id for job_id in ids
            if pr.load_status(job_id, include_worker=False).get("project_id")
        ]
        if not attached:
            messagebox.showinfo("无需处理", "选中的任务没有归属小说项目。")
            return
        if not messagebox.askyesno(
            "移出小说项目",
            f"确定将 {len(attached)} 个任务移出项目吗？\n"
            "任务、视频和项目共享资料都不会被删除。",
        ):
            return
        errors = []
        for job_id in attached:
            try:
                pr.remove_job_from_project(job_id)
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._rebuild_project_tree()
        self._refresh_jobs()
        if errors:
            messagebox.showerror("部分任务移出失败", "\n".join(errors))

    def _assign_selected_jobs_to_current_project(self):
        project_id = self._selected_project_filter()
        if not project_id or project_id == "__independent__":
            messagebox.showwarning("没有选择项目", "请先在项目树中选择一个具体项目。")
            return
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在下方任务队列中选择任务。")
            return
        project = pr.load_novel_project(project_id)
        if not messagebox.askyesno(
            "加入小说项目",
            f"确定将 {len(ids)} 个任务加入《{project.get('name') or project_id}》吗？\n"
            "如果任务原来属于其他项目，会先解除旧归属。",
        ):
            return
        errors = []
        for job_id in ids:
            try:
                status = pr.load_status(job_id, include_worker=False)
                old_project_id = str(status.get("project_id") or "")
                if old_project_id and old_project_id != project_id:
                    pr.remove_job_from_project(job_id)
                source = str(status.get("source_path") or status.get("input") or "")
                episode = int(
                    status.get("project_episode")
                    or status.get("series_episode")
                    or pr.infer_project_episode(source)
                    or 0
                )
                pr.assign_job_to_project(
                    job_id,
                    project_id,
                    episode=episode,
                    source_path=source,
                )
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        self._rebuild_project_tree()
        self._refresh_jobs()
        if errors:
            messagebox.showerror("部分任务加入失败", "\n".join(errors))

    def _assign_selected_jobs_to_project_dialog(self):
        ids = self._selected_job_ids()
        if not ids:
            messagebox.showwarning("没有选择任务", "请先在任务队列中选择任务。")
            return
        available = pr.list_novel_projects()
        names = [str(project.get("name") or "") for project in available]
        hint = "、".join(names[:8]) if names else "当前还没有项目"
        name = simpledialog.askstring(
            "加入小说项目",
            "请输入已有项目名称；如果名称不存在，会询问是否新建。\n\n"
            f"现有项目：{hint}",
            parent=self.root,
        )
        if not name or not name.strip():
            return
        clean_name = name.strip()
        project = next(
            (item for item in available if str(item.get("name") or "").strip() == clean_name),
            None,
        )
        if project is None:
            if not messagebox.askyesno(
                "创建小说项目",
                f"没有找到《{clean_name}》。是否创建这个新项目？",
            ):
                return
            source_directories = []
            for job_id in ids:
                status = pr.load_status(job_id, include_worker=False)
                source = str(status.get("source_path") or status.get("input") or "")
                if source and Path(source).suffix:
                    source_directories.append(str(Path(source).expanduser().parent))
            project = pr.create_novel_project(
                clean_name,
                source_directories=source_directories,
            )
        # Retain the task selection while assigning; the project tab will be
        # rebuilt only after every status and project index has been updated.
        errors = []
        for job_id in ids:
            try:
                status = pr.load_status(job_id, include_worker=False)
                old_project_id = str(status.get("project_id") or "")
                if old_project_id and old_project_id != project["project_id"]:
                    pr.remove_job_from_project(job_id)
                source = str(status.get("source_path") or status.get("input") or "")
                episode = int(
                    status.get("project_episode")
                    or status.get("series_episode")
                    or pr.infer_project_episode(source)
                    or 0
                )
                pr.assign_job_to_project(
                    job_id,
                    str(project["project_id"]),
                    episode=episode,
                    source_path=source,
                )
            except Exception as exc:
                errors.append(f"{job_id}: {exc}")
        if hasattr(self, "project_tree"):
            self._rebuild_project_tree()
        self._refresh_jobs()
        if errors:
            messagebox.showerror("部分任务加入失败", "\n".join(errors))

    def _open_selected_project_dir(self):
        project_id = self._selected_project_filter()
        if not project_id or project_id == "__independent__":
            messagebox.showwarning("没有选择项目", "请先选择一个具体的小说项目。")
            return
        path = pr.novel_project_dir(project_id)
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            elif sys.platform == "win32":
                __import__("os").startfile(str(path))
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            messagebox.showerror("打开项目文件夹失败", str(exc))

    def _show_project_details(self):
        project_id = self._selected_project_filter()
        if not project_id or project_id == "__independent__":
            messagebox.showwarning("没有选择项目", "请先选择一个具体的小说项目。")
            return
        project = pr.load_novel_project(project_id)
        directory = pr.novel_project_dir(project_id)
        profiles = {}
        try:
            profiles = json.loads(
                (directory / "character_profiles.json").read_text(encoding="utf-8")
            )
        except Exception:
            profiles = {}
        relationships = {}
        try:
            relationships = json.loads(
                (directory / "character_relationships.json").read_text(encoding="utf-8")
            )
        except Exception:
            relationships = {}
        characters = [
            str(item.get("name") or "")
            for item in profiles.get("characters") or []
            if isinstance(item, dict) and str(item.get("name") or "")
        ]
        sources = [str(value) for value in project.get("source_directories") or []]
        new_name = simpledialog.askstring(
            "项目详情/改名",
            f"项目：{project.get('name') or project_id}\n"
            f"任务数：{len(project.get('jobs') or [])}\n"
            f"人物数：{len(characters)}\n"
            f"人物关系：{len(relationships.get('relationships') or [])}"
            + (f"\n人物：{'、'.join(characters[:12])}" if characters else "")
            + (f"\n来源：{sources[0]}" if sources else "")
            + "\n\n可在下面修改项目名称；保持原名直接确定即可。",
            initialvalue=str(project.get("name") or ""),
            parent=self.root,
        )
        if not new_name or new_name.strip() == str(project.get("name") or "").strip():
            return
        try:
            pr.rename_novel_project(project_id, new_name.strip())
        except Exception as exc:
            messagebox.showerror("项目改名失败", str(exc))
            return
        self._rebuild_project_tree()
        self._refresh_jobs()

    def _show_project_characters(self):
        project_id = self._selected_project_filter()
        if not project_id or project_id == "__independent__":
            messagebox.showwarning("没有选择项目", "请先选择一个具体的小说项目。")
            return
        project = pr.load_novel_project(project_id)
        win = tk.Toplevel(self.root)
        win.title(f"人物档案｜{project.get('name') or project_id}")
        win.geometry("920x460")
        win.transient(self.root)
        box = ttk.Frame(win, padding=10)
        box.pack(fill=tk.BOTH, expand=True)
        ttk.Label(
            box,
            text="“已确认锁定”的人物不会被后续分集自动分析覆盖。",
            foreground="#666",
        ).pack(anchor=tk.W, pady=(0, 8))
        columns = ("name", "aliases", "importance", "status", "reference")
        tree = ttk.Treeview(box, columns=columns, show="headings", selectmode="browse")
        labels = {
            "name": "人物",
            "aliases": "别名",
            "importance": "重要程度",
            "status": "记录状态",
            "reference": "人设图",
        }
        widths = {"name": 130, "aliases": 180, "importance": 110, "status": 110, "reference": 340}
        for column in columns:
            tree.heading(column, text=labels[column])
            tree.column(column, width=widths[column], minwidth=70, anchor=tk.W)
        tree.pack(fill=tk.BOTH, expand=True)
        identities: dict[str, str] = {}
        reference_paths: dict[str, str] = {}

        def refresh():
            tree.delete(*tree.get_children())
            identities.clear()
            reference_paths.clear()
            payload = pr.load_project_character_profiles(project_id)
            for index, character in enumerate(payload.get("characters") or []):
                if not isinstance(character, dict):
                    continue
                iid = f"character_{index}"
                identity = str(character.get("trigger") or character.get("name") or iid)
                status = str(character.get("record_status") or "auto")
                reference = str(character.get("reference_image") or "")
                tree.insert(
                    "",
                    tk.END,
                    iid=iid,
                    values=(
                        str(character.get("name") or ""),
                        "、".join(str(value) for value in character.get("aliases") or []),
                        str(character.get("importance") or ""),
                        "已确认锁定"
                        if status == "confirmed"
                        else "待确认冲突"
                        if status == "conflicted"
                        else "自动分析",
                        reference,
                    ),
                )
                identities[iid] = identity
                reference_paths[iid] = reference

        def set_status(status: str):
            selection = tree.selection()
            if not selection:
                messagebox.showwarning("没有选择人物", "请先选择一个人物。", parent=win)
                return
            try:
                pr.set_project_character_record_status(
                    project_id,
                    identities[str(selection[0])],
                    status,
                )
            except Exception as exc:
                messagebox.showerror("更新人物状态失败", str(exc), parent=win)
                return
            refresh()

        def open_reference():
            selection = tree.selection()
            path = Path(reference_paths.get(str(selection[0]), "")) if selection else Path()
            if not selection or not path.is_file():
                messagebox.showwarning("没有人设图", "这个人物还没有可打开的人设图。", parent=win)
                return
            try:
                if sys.platform == "darwin":
                    subprocess.Popen(["open", str(path)])
                elif sys.platform == "win32":
                    __import__("os").startfile(str(path))
                else:
                    subprocess.Popen(["xdg-open", str(path)])
            except Exception as exc:
                messagebox.showerror("打开人设图失败", str(exc), parent=win)

        actions = ttk.Frame(box)
        actions.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(actions, text="确认并锁定", command=lambda: set_status("confirmed")).pack(side=tk.LEFT)
        ttk.Button(actions, text="取消锁定", command=lambda: set_status("auto")).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(actions, text="打开人设图", command=open_reference).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(actions, text="关闭", command=win.destroy).pack(side=tk.RIGHT)
        refresh()

    def _archive_selected_project(self):
        project_id = self._selected_project_filter()
        if not project_id or project_id == "__independent__":
            messagebox.showwarning("没有选择项目", "请先选择一个具体的小说项目。")
            return
        project = pr.load_novel_project(project_id)
        if not messagebox.askyesno(
            "删除小说项目",
            f"确定删除项目《{project.get('name') or project_id}》吗？\n\n"
            "项目内任务和视频不会删除，只会解除项目归属。\n"
            "共享人物资料和人设图会移动到 data/projects/.trash，仍可人工恢复。",
            icon=messagebox.WARNING,
        ):
            return
        try:
            destination = pr.archive_novel_project(project_id)
        except Exception as exc:
            messagebox.showerror("删除项目失败", str(exc))
            return
        self._rebuild_project_tree()
        self._refresh_jobs()
        messagebox.showinfo("项目已删除", f"共享资料已移到：\n{destination}")

    def _migrate_legacy_projects(self):
        if not messagebox.askyesno(
            "迁移旧系列",
            "程序会把旧任务中相同系列标记的分集建立为小说项目，并复制旧人物档案。\n"
            "不会移动或删除旧任务、人设图和视频。继续吗？",
        ):
            return
        try:
            created = pr.migrate_legacy_series_projects()
        except Exception as exc:
            messagebox.showerror("迁移失败", str(exc))
            return
        self._rebuild_project_tree()
        self._refresh_jobs()
        messagebox.showinfo("迁移完成", f"已建立 {len(created)} 个小说项目。")

    def _choose_task_category_root(self):
        selected = filedialog.askdirectory(
            title="选择任务文本来源的分类根目录",
            initialdir=self.task_category_root_var.get().strip() or str(Path.home()),
        )
        if not selected:
            return
        self.task_category_root_var.set(str(Path(selected).expanduser()))
        config.set("task_category_root", self.task_category_root_var.get().strip())
        config.set("task_category_selected_path", "")
        config.save()
        self.job_tree.selection_remove(self.job_tree.selection())
        self._selected_job = ""
        self._rebuild_task_category_tree()
        self._refresh_jobs(force=True)

    def _clear_task_category_root(self):
        self.task_category_root_var.set("")
        config.set("task_category_root", "")
        config.set("task_category_selected_path", "")
        config.save()
        self.job_tree.selection_remove(self.job_tree.selection())
        self._selected_job = ""
        self._rebuild_task_category_tree()
        self._refresh_jobs(force=True)

    def _on_task_category_sort_changed(self, _event=None):
        if not getattr(self, "_task_category_active", False):
            return
        config.set("task_category_sort", self.task_category_sort_var.get())
        config.set("task_category_direction", self.task_category_direction_var.get())
        config.save()
        self.job_tree.selection_remove(self.job_tree.selection())
        self._selected_job = ""
        self._refresh_jobs(force=True)

    def _on_task_category_selected(self, _event=None):
        if not getattr(self, "_task_category_active", False):
            return
        selection = self.task_category_tree.selection()
        selected_path = (
            self._task_category_paths.get(str(selection[0]), "")
            if selection else ""
        )
        config.set("task_category_root", self.task_category_root_var.get().strip())
        config.set("task_category_selected_path", selected_path)
        config.set("task_category_sort", self.task_category_sort_var.get())
        config.set("task_category_direction", self.task_category_direction_var.get())
        config.save()
        self.job_tree.selection_remove(self.job_tree.selection())
        self._selected_job = ""
        self._refresh_jobs(force=True)

    def _selected_task_category_path(self) -> Path | None:
        selection = self.task_category_tree.selection()
        if selection:
            value = self._task_category_paths.get(str(selection[0]), "")
            if value:
                return Path(value).expanduser()
        root = self.task_category_root_var.get().strip()
        return Path(root).expanduser() if root else None

    def _rebuild_task_category_tree(self):
        tree = self.task_category_tree
        previous_path = str(config.get("task_category_selected_path", "") or "")
        selection = tree.selection()
        if selection:
            previous_path = self._task_category_paths.get(str(selection[0]), "")
        tree.delete(*tree.get_children())
        self._task_category_paths.clear()

        rows = pr.list_jobs(limit=10000)
        root_text = self.task_category_root_var.get().strip()
        if not root_text:
            local_count = 0
            for row in rows:
                _source, directory = self._saved_task_source(row.get("_status") or pr.load_status(row["job_id"], include_worker=False))
                local_count += int(directory is not None)
            all_iid = tree.insert("", tk.END, text="全部来源", values=(len(rows),), open=True)
            self._task_category_paths[all_iid] = ""
            local_iid = tree.insert(all_iid, tk.END, text="本地文件任务", values=(local_count,))
            unclassified_iid = tree.insert(
                all_iid,
                tk.END,
                text="书库 / 粘贴 / 未分类",
                values=(len(rows) - local_count,),
            )
            self._task_category_paths[local_iid] = "__local__"
            self._task_category_paths[unclassified_iid] = "__unclassified__"
            selected_iid = {
                "__local__": local_iid,
                "__unclassified__": unclassified_iid,
            }.get(previous_path, all_iid)
            tree.selection_set(selected_iid)
            tree.see(selected_iid)
            return

        root = Path(root_text).expanduser().resolve(strict=False)
        counts: dict[Path, int] = {root: 0}
        children: dict[Path, set[Path]] = {}
        for row in rows:
            _source, directory = self._saved_task_source(row.get("_status") or pr.load_status(row["job_id"], include_worker=False))
            if not self._path_is_within(directory, root):
                continue
            directory = directory.resolve(strict=False)
            counts[root] = counts.get(root, 0) + 1
            relative_parts = directory.relative_to(root).parts
            parent = root
            for part in relative_parts:
                child = parent / part
                children.setdefault(parent, set()).add(child)
                counts[child] = counts.get(child, 0) + 1
                parent = child

        root_label = root.name or str(root)
        root_iid = tree.insert("", tk.END, text=root_label, values=(counts.get(root, 0),), open=True)
        self._task_category_paths[root_iid] = str(root)

        def insert_children(parent_iid: str, parent_path: Path):
            ordered = sorted(children.get(parent_path, set()), key=lambda path: self._natural_task_key(path.name))
            for child_path in ordered:
                label = child_path.name
                if not child_path.exists():
                    label += "（来源缺失）"
                iid = tree.insert(parent_iid, tk.END, text=label, values=(counts.get(child_path, 0),))
                self._task_category_paths[iid] = str(child_path)
                insert_children(iid, child_path)

        insert_children(root_iid, root)
        selected_iid = next(
            (iid for iid, path in self._task_category_paths.items() if path == previous_path),
            root_iid,
        )
        tree.selection_set(selected_iid)
        tree.see(selected_iid)

    def _select_all_visible_jobs(self):
        rows = self.job_tree.get_children()
        if not rows:
            messagebox.showinfo("没有可选任务", "当前目录和排序条件下没有任务。")
            return
        self.job_tree.selection_set(rows)
        self.job_tree.focus(rows[0])
        self.job_tree.see(rows[0])
        self._on_job_select()

    def _classified_job_rows(self) -> list[tuple[dict, dict]]:
        # list_jobs already loaded each status to construct its row.  Reusing
        # that payload halves the synchronous file reads when switching
        # categories or sorting a large library.
        rows_with_status = [
            (row, row.get("_status") or pr.load_status(row["job_id"]))
            for row in pr.list_jobs(limit=10000)
        ]
        tree_selection = self.task_category_tree.selection()
        special_filter = (
            self._task_category_paths.get(str(tree_selection[0]), "")
            if tree_selection else ""
        )
        if special_filter == "__local__":
            rows_with_status = [
                (row, status)
                for row, status in rows_with_status
                if self._saved_task_source(status)[1] is not None
            ]
        elif special_filter == "__unclassified__":
            rows_with_status = [
                (row, status)
                for row, status in rows_with_status
                if self._saved_task_source(status)[1] is None
            ]
        else:
            filter_path = self._selected_task_category_path()
            if filter_path is not None:
                rows_with_status = [
                    (row, status)
                    for row, status in rows_with_status
                    if self._path_is_within(self._saved_task_source(status)[1], filter_path)
                ]

        sort_name = self.task_category_sort_var.get()
        reverse = self.task_category_direction_var.get() == "降序"

        def added_time(job_id: str) -> float:
            try:
                stat = pr.job_dir_for(job_id).stat()
                return float(getattr(stat, "st_birthtime", stat.st_ctime))
            except OSError:
                return 0.0

        def source_mtime(status: dict) -> float:
            source, _directory = self._saved_task_source(status)
            try:
                return float(source.stat().st_mtime) if source else 0.0
            except OSError:
                return 0.0

        def sort_key(item: tuple[dict, dict]):
            row, status = item
            if sort_name == "添加日期":
                return (added_time(row["job_id"]), self._natural_task_key(row["job_id"]))
            if sort_name == "文本修改日期":
                return (source_mtime(status), self._natural_task_key(row["job_id"]))
            if sort_name == "任务更新时间":
                return (str(status.get("updated_at") or ""), self._natural_task_key(row["job_id"]))
            if sort_name == "制作阶段":
                return (
                    str(row.get("stage_display") or row.get("stage") or ""),
                    self._natural_task_key(row.get("title") or row["job_id"]),
                )
            return self._natural_task_key(row.get("title") or row["job_id"])

        rows_with_status.sort(key=sort_key, reverse=reverse)
        return rows_with_status

    def _pronunciation_dictionary_status_text(self, job_id: str, status: dict) -> str:
        """Show generated dictionaries as made, not as absent manual files."""
        if status.get("pronunciation_dictionary"):
            return f"已附加 {int(status.get('pronunciation_dictionary_entries') or 0)}条"
        auto_path = pr.job_dir_for(job_id) / pr.TTS_AUTO_PRONUNCIATION_DICTIONARY
        if auto_path.exists():
            try:
                entries = len(pr.parse_pronunciation_dictionary(auto_path.read_text(encoding="utf-8-sig")))
            except Exception:
                entries = 0
            return f"已制作 {entries}条" if entries else "已制作"
        if bool(config.get("tts_profile_pronunciation_enabled", True)):
            try:
                profile = str(config.get("active_profile", "配置1") or "配置1")
                if int(pr.profile_pronunciation_dictionary_info(profile).get("entries") or 0):
                    return "共用词库" if config.get("tts_pronunciation_dictionary_scope", "profile") == "shared" else "配置词库"
            except Exception:
                pass
        return "未制作"

    def _short_queue_status(self, job_id: str, status: dict) -> str:
        """Return a compact, per-job Short state for the queue table."""
        schedule_state = str(status.get("short_schedule_state") or "").strip().lower()
        schedule_labels = {
            "queued": "Short 预约队列中",
            "submitting": "Short 正在提交",
            "scheduled": "✓ Short 已上传",
            "needs_review": "Short 预约需检查",
            "failed": "Short 定时失败",
            # A cancelled request must not look like it might still upload.
            "cancelled": "Short 未预约",
        }
        if schedule_state in schedule_labels:
            return schedule_labels[schedule_state]
        short_path = Path(str(status.get("short_video") or pr.short_video_output_path(pr.job_dir_for(job_id))))
        if short_path.exists() and short_path.stat().st_size >= 100:
            return "已完成"
        if str(status.get("short_error") or "").strip():
            return "失败"
        if str(status.get("stage") or "") == "short":
            return "制作中"

        snapshot = pr._read_json(pr.job_dir_for(job_id) / pr.SETTINGS_SNAPSHOT_FILE, {})
        if isinstance(snapshot, dict) and bool(snapshot.get("short_video_enabled", False)):
            return "待生成"
        # Queued jobs do not have a settings snapshot until first dispatched.
        if bool(config.get("short_video_enabled", False)):
            return "待生成"
        return "未开启"

    def _job_table_poll_key(self):
        """Return a cheap change token for the unfiltered task table.

        ``status.json`` is atomically replaced whenever a job reports progress,
        so its timestamp is sufficient to tell whether the expensive table
        data needs to be loaded again.  Include the two sidecar files that can
        affect visible worker/upload state without a status rewrite.
        """
        try:
            entries = []
            for job_dir in pr.JOBS_DIR.iterdir():
                if not job_dir.is_dir():
                    continue
                timestamps = []
                for filename in ("status.json", "worker.pid", "upload_result.json"):
                    try:
                        timestamps.append((filename, (job_dir / filename).stat().st_mtime_ns))
                    except OSError:
                        timestamps.append((filename, 0))
                entries.append((job_dir.name, tuple(timestamps)))
            return tuple(sorted(entries))
        except OSError:
            # If the jobs directory is transiently unavailable, retain the
            # previous display and let the normal full refresh recover later.
            return None

    def _refresh_jobs(self, *, force: bool = False):
        # Polling used to delete and recreate every row every 2.5 seconds.
        # That silently cleared the selection just as an operator clicked a
        # task action.  Preserve both the selected rows and viewport across a
        # data refresh so task actions always operate on the visible choice.
        category_active = getattr(self, "_task_category_active", False)
        project_active = getattr(self, "_project_tab_active", False)
        base_poll_key = self._job_table_poll_key()
        if category_active:
            selected = self.task_category_tree.selection()
            selected_path = self._task_category_paths.get(str(selected[0]), "") if selected else ""
            poll_key = ("category", base_poll_key, selected_path,
                        self.task_category_sort_var.get(), self.task_category_direction_var.get())
            # Sorting/classification requires source-path checks for the full
            # archive.  A fast progress update does not need to interrupt a
            # click every 2.5 seconds; coalesce it to at most once per 10 s.
            if not force and time.monotonic() < self._next_category_table_refresh_at:
                return
        elif project_active:
            poll_key = None
        else:
            poll_key = base_poll_key
        if not force and poll_key is not None and poll_key == self._job_table_refresh_key:
            return

        selected_ids = list(self.job_tree.selection())
        focused_id = self.job_tree.focus()
        yview = self.job_tree.yview()
        xview = self.job_tree.xview()
        self.job_tree.delete(*self.job_tree.get_children())
        self._job_table_full_values: dict[str, dict[str, str]] = {}
        inserted_ids: set[str] = set()
        rows_with_status = (
            self._classified_job_rows()
            if getattr(self, "_task_category_active", False)
            else self._project_job_rows()
            if getattr(self, "_project_tab_active", False)
            else [(row, row.get("_status") or pr.load_status(row["job_id"])) for row in pr.list_jobs(limit=500)]
        )
        for row, st in rows_with_status:
            worker = f"PID {st.get('worker_pid')}" if st.get("worker_alive") else ""
            full_values = {
                "title": str(row.get("title", "") or ""),
                "video": str(row.get("video", "") or ""),
                "scheduled_at": self._scheduled_queue_time(st),
                "channel": self._upload_channel_name(row["job_id"], st),
                "uploaded_at": self._uploaded_queue_time(row["job_id"]),
                "youtube": self._youtube_queue_status(row["job_id"], st),
            }
            self._job_table_full_values[str(row["job_id"])] = full_values
            values = (
                self._display_job_id(row["job_id"]),
                row.get("stage_display", row.get("stage", "")),
                self._short_queue_status(str(row["job_id"]), st),
                f"{float(row.get('progress') or 0) * 100:.0f}%",
                worker,
                "导入 MP3" if st.get("audio_mode") == "imported" else "TTS",
                self._pronunciation_dictionary_status_text(str(row["job_id"]), st),
                self._display_job_column("title", full_values["title"]),
                self._display_job_column("video", full_values["video"]),
                self._display_job_column("scheduled_at", full_values["scheduled_at"]),
                self._display_job_column("channel", full_values["channel"]),
                self._display_job_column("uploaded_at", full_values["uploaded_at"]),
                self._display_job_column("youtube", full_values["youtube"]),
            )
            self.job_tree.insert("", tk.END, iid=row["job_id"], values=values)
            inserted_ids.add(str(row["job_id"]))
        retained = [job_id for job_id in selected_ids if job_id in inserted_ids]
        if retained:
            self.job_tree.selection_set(retained)
            self.job_tree.focus(focused_id if focused_id in retained else retained[0])
            self.job_tree.see(retained[0])
        elif self._selected_job and self._selected_job not in inserted_ids:
            self._selected_job = ""
        if yview:
            self.job_tree.yview_moveto(yview[0])
        if xview:
            self.job_tree.xview_moveto(xview[0])
        self._update_job_selection_count()
        self._job_table_refresh_key = poll_key
        if category_active:
            self._next_category_table_refresh_at = time.monotonic() + 10.0

    def _youtube_queue_status(self, job_id: str, status: dict) -> str:
        """Return a clear upload state for the queue's YouTube column."""
        if bool(status.get("youtube_manually_marked_uploaded")):
            return "✓ 上传成功"
        schedule_state = str(status.get("publish_schedule_state") or "").strip().lower()
        schedule_labels = {
            "queued": "预约队列中",
            "submitting": "正在提交定时",
            "scheduled": "✓ 已上传",
            "needs_review": "预约需要检查",
            "failed": "定时提交失败",
            # "已跳过" is ambiguous in a long queue.  State the outcome
            # plainly so operators know this job will not be uploaded.
            "cancelled": "未预约",
        }
        if schedule_state in schedule_labels:
            return schedule_labels[schedule_state]
        youtube_url = str(status.get("youtube_url") or "").strip()
        if youtube_url:
            return "✓ 已上传"

        if str(status.get("stage") or "").strip().lower() == "upload":
            try:
                progress = max(0, min(100, round(float(status.get("upload_progress") or 0))))
            except (TypeError, ValueError):
                progress = 0
            return f"上传中 {progress}%"

        if str(status.get("upload_error") or "").strip():
            return "上传失败"

        # YouTube often does not return a watch URL immediately after a
        # scheduled upload.  Use its saved receipt so this is not shown as a
        # blank cell and an operator does not accidentally upload it twice.
        receipt_path = pr.job_dir_for(str(job_id)) / "upload_result.json"
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.exists() else {}
        except (OSError, json.JSONDecodeError):
            receipt = {}
        if isinstance(receipt, dict):
            schedule_status = str(receipt.get("schedule_status") or "").strip().lower()
            publish_mode = str(receipt.get("publish_mode") or "").strip().lower()
            scheduled_at = str(receipt.get("scheduled_at") or "").strip()
            if schedule_status == "scheduled" or publish_mode == "scheduled":
                time_text = scheduled_at.replace("T", " ") if scheduled_at else ""
                return f"✓ 已上传·定时 {time_text}".strip()
            if str(receipt.get("video_id") or "").strip() or str(receipt.get("url") or "").strip():
                return "✓ 已上传"

        return "未上传"

    @staticmethod
    def _scheduled_queue_time(status: dict) -> str:
        # Once a request is cancelled it no longer has an appointment.  Keep
        # the old timestamp in status.json for audit/retry purposes, but do
        # not show it as an active reservation in the task list.
        if str(status.get("publish_schedule_state") or "").strip().lower() == "cancelled":
            return ""
        value = str(status.get("publish_scheduled_at") or "").strip()
        try:
            scheduled = datetime.strptime(value, "%Y-%m-%dT%H:%M")
            return f"{scheduled.month}.{scheduled.day}-{scheduled:%H:%M}"
        except ValueError:
            return ""

    @staticmethod
    def _read_upload_receipt(job_id: str) -> dict:
        """Return the latest *confirmed* main-video upload receipt.

        ``upload_result.json`` keeps an ``uploads`` list when a task targets
        multiple profiles.  Older versions mirrored the first entry at the
        top level, which made a re-upload look like it used the old channel.
        Do not fall back to a planned channel: this column is an audit of the
        last upload that actually completed.
        """
        receipt_path = pr.job_dir_for(str(job_id)) / "upload_result.json"
        try:
            value = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.exists() else {}
        except (OSError, json.JSONDecodeError):
            value = {}
        if not isinstance(value, dict):
            return {}

        candidates = value.get("uploads")
        if not isinstance(candidates, list):
            candidates = []
        # Include the top-level shape for receipts made by older versions.
        candidates = [value] + [item for item in candidates if isinstance(item, dict)]
        for item in reversed(candidates):
            state = str(item.get("schedule_status") or "").strip().lower()
            if (
                str(item.get("video_id") or "").strip()
                or str(item.get("url") or "").strip()
                or state in {"scheduled", "published"}
            ):
                return dict(item)
        return {}

    def _upload_channel_name(self, job_id: str, status: dict) -> str:
        """Return the channel of the latest successful upload only."""
        receipt = self._read_upload_receipt(job_id)
        return str(
            receipt.get("channel")
            or receipt.get("profile")
            or ""
        ).strip()

    def _uploaded_queue_time(self, job_id: str) -> str:
        """Show the actual submit time; old receipts fall back to their mtime."""
        receipt_path = pr.job_dir_for(str(job_id)) / "upload_result.json"
        receipt = self._read_upload_receipt(job_id)
        if not receipt:
            return ""
        value = str(receipt.get("uploaded_at") or "").strip()
        if value:
            try:
                uploaded = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return f"{uploaded.month}.{uploaded.day}-{uploaded:%H:%M}"
            except ValueError:
                return value.replace("T", " ")
        try:
            if receipt_path.exists():
                uploaded = datetime.fromtimestamp(receipt_path.stat().st_mtime)
                return f"{uploaded.month}.{uploaded.day}-{uploaded:%H:%M}"
        except OSError:
            pass
        return ""

    def _job_tree_font(self):
        font = getattr(self, "_job_id_font", None)
        if font is None:
            font_spec = ttk.Style(self.root).lookup("Treeview", "font") or (UI_FONT, UI_FONT_SIZE)
            font = tkfont.Font(root=self.root, font=font_spec)
            self._job_id_font = font
        return font

    def _remember_job_column_resize_start(self, event):
        """Record only header-separator drags, not ordinary table clicks."""
        self._job_tree_column_resize_started = (
            self.job_tree.identify_region(event.x, event.y) == "separator"
        )

    def _finish_job_column_resize(self, _event):
        """Persist the operator's table widths after a header drag completes."""
        if getattr(self, "_job_tree_column_resize_started", False):
            self._job_tree_column_resize_started = False
            widths = {
                column: int(self.job_tree.column(column, "width"))
                for column in self.job_tree["columns"]
            }
            if widths != config.get("job_table_column_widths", {}):
                config.set("job_table_column_widths", widths)
                try:
                    config.save()
                except OSError:
                    # A transient settings write issue should not make a normal
                    # table resize fail or interfere with task selection.
                    pass
        self.root.after_idle(self._refresh_job_table_display)

    def _display_job_column(self, column: str, value: str) -> str:
        """Fit long table content to a resizable column with a visible ellipsis."""
        text = str(value or "")
        if not text:
            return ""
        try:
            available = max(24, int(self.job_tree.column(column, "width")) - 14)
            font = self._job_tree_font()
        except Exception:
            return text
        if font.measure(text) <= available:
            return text

        if column == "title":
            visible = ""
            for char in text:
                candidate = f"{visible}{char}…"
                if font.measure(candidate) > available:
                    break
                visible += char
            return f"{visible}…" if visible else "…"

        head = ""
        tail = ""
        # Paths and URLs are usually distinguished by their filename/video ID,
        # so reserve useful space for the end before revealing more of the start.
        for tail_length in range(1, min(12, len(text)) + 1):
            next_tail = text[-tail_length:]
            if font.measure(f"…{next_tail}") > available:
                break
            tail = next_tail
        while len(head) + len(tail) < len(text):
            next_head = text[:len(head) + 1]
            if font.measure(f"{next_head}…{tail}") > available:
                break
            head = next_head
        return f"{head}…{tail}"

    def _display_job_id(self, job_id: str) -> str:
        """Fit the visible ID to the current column while retaining its suffix."""
        text = str(job_id or "")
        try:
            available = max(24, int(self.job_tree.column("job_id", "width")) - 14)
            font = self._job_tree_font()
        except Exception:
            return text
        if font.measure(text) <= available:
            return text

        suffix_length = min(6, max(1, len(text) - 2))
        suffix = text[-suffix_length:]
        head_length = 1
        candidate = f"{text[:head_length]}…{suffix}"
        while suffix_length > 1 and font.measure(candidate) > available:
            suffix_length -= 1
            suffix = text[-suffix_length:]
            candidate = f"{text[:head_length]}…{suffix}"
        while head_length < len(text) - suffix_length:
            next_candidate = f"{text[:head_length + 1]}…{suffix}"
            if font.measure(next_candidate) > available:
                break
            head_length += 1
            candidate = next_candidate
        return candidate

    def _refresh_job_table_display(self):
        """Reveal or hide long cell content after the operator resizes columns."""
        columns = list(self.job_tree["columns"])
        for iid in self.job_tree.get_children():
            values = list(self.job_tree.item(iid, "values"))
            if values:
                values[0] = self._display_job_id(str(iid))
                full_values = getattr(self, "_job_table_full_values", {}).get(str(iid), {})
                for column in ("title", "video", "scheduled_at", "channel", "uploaded_at", "youtube"):
                    index = columns.index(column)
                    values[index] = self._display_job_column(column, full_values.get(column, values[index]))
                self.job_tree.item(iid, values=values)

    def _poll_jobs(self):
        # A killed worker cannot run its ``finally`` handler, which normally
        # advances the durable queue. Repair stale records and fill one newly
        # available worker slot while the GUI remains open.
        if time.monotonic() >= self._next_worker_recovery_at:
            self._next_worker_recovery_at = time.monotonic() + 15.0
            try:
                recovered = pr.recover_interrupted_workers()
                started = pr.start_next_queued_job()
                if recovered:
                    self._append_probe_log(f"[队列恢复] 已处理 {len(recovered)} 个异常中断的工作进程记录。")
                if started:
                    self._append_probe_log(f"[队列恢复] 已启动排队任务：{started[0]}")
            except Exception as exc:
                self._append_probe_log(f"[队列恢复] 检查失败，将自动重试：{redact_secret_text(exc)}")
        self._refresh_jobs()
        # This scan reads every task's status.  It only needs to be prompt
        # enough for an operator decision, not to run alongside every table
        # paint (which is especially costly with a large archive).
        if time.monotonic() >= self._next_image_failure_scan_at:
            self._next_image_failure_scan_at = time.monotonic() + 15.0
            self._prompt_image_failure_choices()
        self.root.after(2500, self._poll_jobs)

    def _youtube_schedule_receipt_exists(self, item: dict) -> bool:
        job_id = str(item.get("job_id") or "")
        if bool(item.get("publish_main")):
            receipt = pr._read_json(pr.job_dir_for(job_id) / "upload_result.json", {})
            main_scheduled = isinstance(receipt, dict) and (
                str(receipt.get("schedule_status") or "").strip().lower() == "scheduled"
                or str(receipt.get("publish_mode") or "").strip().lower() == "scheduled"
            )
            if not main_scheduled:
                return False
        if bool(item.get("publish_short")):
            short_receipt = pr._read_json(pr.job_dir_for(job_id) / "short_upload_result.json", {})
            short_scheduled = isinstance(short_receipt, dict) and (
                str(short_receipt.get("schedule_status") or "").strip().lower() == "scheduled"
                or str(short_receipt.get("publish_mode") or "").strip().lower() == "scheduled"
            )
            if not short_scheduled:
                return False
        return bool(item.get("publish_main")) or bool(item.get("publish_short"))

    def _recover_youtube_schedule_queue(self) -> None:
        """Resolve an interrupted Studio submit without risking a duplicate video."""
        self._youtube_schedule_submission_running = False
        self._youtube_schedule_submission_entry_id = ""
        items = youtube_schedule_queue.recover_interrupted(self._youtube_schedule_receipt_exists)
        self._youtube_schedule_queue_recovered = True
        for item in items:
            state = str(item.get("state") or "")
            if state not in {"scheduled", "needs_review"}:
                continue
            job_id = str(item.get("job_id") or "")
            if not job_id:
                continue
            error = str(item.get("last_error") or "请到 YouTube Studio 检查预约状态。")
            updates = {}
            if state == "scheduled":
                if bool(item.get("publish_main")):
                    updates.update({"publish_schedule_state": "scheduled", "publish_schedule_error": ""})
                if bool(item.get("publish_short")):
                    updates.update({"short_schedule_state": "scheduled", "short_upload_error": ""})
            else:
                if bool(item.get("publish_main")) and not bool(item.get("main_scheduled")):
                    updates.update({"publish_schedule_state": "needs_review", "publish_schedule_error": error})
                if bool(item.get("publish_short")) and not bool(item.get("short_scheduled")):
                    updates.update({"short_schedule_state": "needs_review", "short_upload_error": error})
            if updates:
                pr.write_status(pr.job_dir_for(job_id), **updates)

    def _poll_youtube_schedule_queue(self):
        try:
            if not self._youtube_schedule_queue_recovered:
                self._recover_youtube_schedule_queue()
            self._run_youtube_schedule_queue_once()
        except Exception as exc:
            self._append_probe_log(f"[油管内定时] 检查提交队列失败：{redact_secret_text(exc)}")
        finally:
            self.root.after(1500, self._poll_youtube_schedule_queue)

    def _run_youtube_schedule_queue_once(self) -> None:
        """Start exactly the earliest pending Studio submission, if idle."""
        if self._youtube_schedule_submission_running or self._script_publish_paused:
            return
        item = youtube_schedule_queue.next_pending()
        if item is None:
            return
        entry_id = str(item.get("id") or "")
        job_id = str(item.get("job_id") or "")
        if not entry_id or not job_id:
            return
        marked_submitting = False
        try:
            youtube_schedule_queue.update_item(entry_id, state="submitting", last_error="")
            marked_submitting = True
            status_updates = {}
            if bool(item.get("publish_main")) and not bool(item.get("main_scheduled")):
                status_updates.update({"publish_schedule_state": "submitting", "publish_schedule_error": ""})
            if bool(item.get("publish_short")) and not bool(item.get("short_scheduled")):
                status_updates.update({"short_schedule_state": "submitting", "short_upload_error": ""})
            if status_updates:
                pr.write_status(pr.job_dir_for(job_id), **status_updates)
            self._youtube_schedule_submission_running = True
            self._youtube_schedule_submission_entry_id = entry_id
            threading.Thread(target=self._submit_youtube_schedule_item, args=(item,), daemon=True).start()
        except Exception:
            self._youtube_schedule_submission_running = False
            self._youtube_schedule_submission_entry_id = ""
            if marked_submitting:
                try:
                    youtube_schedule_queue.update_item(
                        entry_id,
                        state="queued",
                        last_error="提交线程未能启动；仍在队列中，将自动重试。",
                    )
                except Exception:
                    pass
            raise

    def _submit_youtube_schedule_item(self, item: dict) -> None:
        """Submit one durable queue item through the existing browser uploader."""
        entry_id = str(item.get("id") or "")
        job_id = str(item.get("job_id") or "")
        profile_name = str(item.get("profile_name") or "")
        target = str(item.get("scheduled_at") or "")
        timezone_text = str(item.get("timezone") or "Asia/Tokyo")
        publish_main = bool(item.get("publish_main"))
        publish_short = bool(item.get("publish_short"))
        main_scheduled = bool(item.get("main_scheduled"))
        short_scheduled = bool(item.get("short_scheduled"))
        upload_generation = self._upload_stop_generation
        active_jobs: list[browser_upload._Job] = []
        try:
            configuration_name = str(item.get("configuration_name") or "").strip()
            if configuration_name:
                config.load_profile(configuration_name)
            config.set("youtube_ab_test_enabled", bool(item.get("ab_test_enabled")))
            main_title = ""
            if publish_main and not main_scheduled:
                main_job = browser_upload._Job()
                active_jobs.append(main_job)
                self._active_browser_upload_jobs[job_id] = main_job
                try:
                    url = pr.upload_completed_job(
                        job_id,
                        on_log=lambda message: pr.append_log(pr.job_dir_for(job_id), message),
                        profile_name_override=profile_name,
                        schedule_enabled_override=True,
                        scheduled_at_override=target,
                        schedule_timezone_override=timezone_text,
                        browser_upload_job=main_job,
                    )
                    if main_job.is_cancelled() or self._upload_batch_should_stop(upload_generation):
                        raise RuntimeError("用户停止了上传")
                    youtube_schedule_queue.update_item(entry_id, main_scheduled=True)
                    main_scheduled = True
                    pr.write_status(
                        pr.job_dir_for(job_id),
                        publish_schedule_state="scheduled",
                        publish_schedule_url=url,
                        publish_schedule_error="",
                    )
                finally:
                    if self._active_browser_upload_jobs.get(job_id) is main_job:
                        self._active_browser_upload_jobs.pop(job_id, None)
            if publish_short and not short_scheduled:
                receipt = pr._read_json(pr.job_dir_for(job_id) / "upload_result.json", {})
                main_title = str(receipt.get("title") or "").strip() if isinstance(receipt, dict) else ""
                if not main_title:
                    raise RuntimeError("没有找到正片实际上传标题，Short 已停止上传")
                short_job = browser_upload._Job()
                active_jobs.append(short_job)
                short_key = f"short:{job_id}"
                self._active_browser_upload_jobs[short_key] = short_job
                try:
                    short_target = datetime.strptime(target, "%Y-%m-%dT%H:%M") + timedelta(
                        minutes=int(item.get("short_offset_minutes") or 0)
                    )
                    short_url = pr.upload_completed_short_job(
                        job_id,
                        main_title,
                        on_log=lambda message: pr.append_log(pr.job_dir_for(job_id), message),
                        profile_name_override=profile_name,
                        scheduled_at_override=short_target.strftime("%Y-%m-%dT%H:%M"),
                        schedule_timezone_override=timezone_text,
                        browser_upload_job=short_job,
                    )
                    if short_job.is_cancelled() or self._upload_batch_should_stop(upload_generation):
                        raise RuntimeError("用户停止了上传")
                    youtube_schedule_queue.update_item(entry_id, short_scheduled=True)
                    short_scheduled = True
                    pr.write_status(
                        pr.job_dir_for(job_id),
                        short_schedule_state="scheduled",
                        short_schedule_url=short_url,
                        short_upload_error="",
                    )
                finally:
                    if self._active_browser_upload_jobs.get(short_key) is short_job:
                        self._active_browser_upload_jobs.pop(short_key, None)
            youtube_schedule_queue.update_item(entry_id, state="scheduled", last_error="")
        except Exception as exc:
            message = redact_secret_text(exc)
            cancelled = any(upload_job.is_cancelled() for upload_job in active_jobs) or self._upload_batch_should_stop(upload_generation)
            if cancelled:
                youtube_schedule_queue.update_item(entry_id, state="queued", last_error="用户停止了上传")
                status_updates = {}
                if publish_main and not main_scheduled:
                    status_updates.update({
                        "publish_schedule_state": "queued",
                        "publish_schedule_error": "用户停止了上传；仍在队列中，可稍后继续。",
                    })
                if publish_short and not short_scheduled:
                    status_updates.update({
                        "short_schedule_state": "queued",
                        "short_upload_error": "用户停止了上传；仍在队列中，可稍后继续。",
                    })
                if status_updates:
                    pr.write_status(pr.job_dir_for(job_id), **status_updates)
            else:
                youtube_schedule_queue.update_item(entry_id, state="failed", last_error=message)
                status_updates = {}
                if publish_main and not main_scheduled:
                    status_updates.update({"publish_schedule_state": "failed", "publish_schedule_error": message})
                if publish_short and not short_scheduled:
                    status_updates.update({"short_schedule_state": "failed", "short_upload_error": message})
                if status_updates:
                    pr.write_status(pr.job_dir_for(job_id), **status_updates)
        finally:
            self.root.after(0, self._finish_youtube_schedule_submission)

    def _finish_youtube_schedule_submission(self) -> None:
        self._youtube_schedule_submission_running = False
        self._youtube_schedule_submission_entry_id = ""
        self._refresh_jobs()

    def _poll_script_publish_queue(self):
        try:
            self._run_script_publish_queue_once()
        except Exception as exc:
            self._append_probe_log(f"[脚本内定时] 检查队列失败：{exc}")
        finally:
            self.root.after(15000, self._poll_script_publish_queue)

    def _run_script_publish_queue_once(self):
        if self._script_publish_paused or self._script_upload_running or not bool(config.get("upload_enabled", False)):
            return
        profiles = _parse_upload_profiles(str(config.get("browser_profiles", "[]") or "[]"))
        active_name = str(config.get("browser_active_profile", "") or "").strip()
        profile = next((item for item in profiles if str(item.get("name") or "") == active_name), profiles[0] if profiles else None)
        if not profile or str(profile.get("publish_mode") or "immediate") != "script":
            return
        profile_name = str(profile.get("name") or "").strip()
        try:
            first_at = datetime.strptime(
                f"{str(profile.get('script_schedule_first_date') or '').strip()} "
                f"{str(profile.get('script_schedule_time') or '').strip()}",
                "%Y-%m-%d %H:%M",
            )
            interval = max(1, int(profile.get("script_schedule_interval_hours") or 24))
            zone = ZoneInfo(str(profile.get("script_schedule_timezone") or "Asia/Tokyo"))
        except (TypeError, ValueError):
            return
        statuses = [(row["job_id"], pr.load_status(row["job_id"])) for row in pr.list_jobs(limit=10000)]
        if not bool(profile.get("script_manual_queue", False)):
            publish_scheduler.ensure_jobs(profile_name, statuses, first_at, interval)
        for queued in publish_scheduler.load_items(profile_name):
            if str(queued.get("state") or "") != "uploading":
                continue
            interrupted_job = str(queued.get("job_id") or "")
            interrupted_status = pr.load_status(interrupted_job)
            known_url = str(interrupted_status.get("youtube_url") or "").strip()
            publish_scheduler.update_item(
                profile_name,
                interrupted_job,
                state="published" if known_url else "needs_review",
                youtube_url=known_url,
                last_error="" if known_url else "软件上次退出时此视频正在上传；为避免重复上传，请到 YouTube Studio 检查。",
            )
        schedule_now = datetime.now(zone).replace(tzinfo=None)
        item = publish_scheduler.due_item(profile_name, now=schedule_now)
        if not item:
            return
        scheduled_text = str(item.get("scheduled_at") or "")
        scheduled_at = datetime.strptime(scheduled_text, "%Y-%m-%dT%H:%M")
        job_id = str(item.get("job_id") or "")
        status = pr.load_status(job_id)
        video = Path(str(status.get("video") or pr.video_output_path(pr.job_dir_for(job_id))))
        ready = not status.get("worker_alive") and video.exists() and video.stat().st_size >= 100
        if not ready:
            if profile.get("script_schedule_unfinished_action") == "next_slot":
                publish_scheduler.postpone_pending(profile_name, scheduled_text, interval)
                pr.append_log(pr.job_dir_for(job_id), f"脚本内定时：视频尚未完成，队列顺延 {interval} 小时")
            return
        if profile.get("script_schedule_missed_action") == "next_slot" and schedule_now > scheduled_at + timedelta(minutes=10):
            publish_scheduler.postpone_pending(profile_name, scheduled_text, interval)
            self._append_probe_log(f"[脚本内定时] 已错过 {scheduled_text.replace('T', ' ')}，整个待发布队列顺延 {interval} 小时。")
            return
        publish_scheduler.update_item(profile_name, job_id, state="uploading", last_error="")
        pr.write_status(
            pr.job_dir_for(job_id),
            publish_schedule_mode="script",
            publish_schedule_state="uploading",
            publish_scheduled_at=scheduled_text,
            publish_schedule_profile=profile_name,
        )
        self._script_upload_running = True
        upload_job = browser_upload._Job()
        self._active_browser_upload_jobs[job_id] = upload_job
        pr.append_log(pr.job_dir_for(job_id), f"脚本内定时：到达 {scheduled_text.replace('T', ' ')}，开始自动上传")

        def worker():
            try:
                url = pr.upload_completed_job(
                    job_id,
                    on_log=lambda message: pr.append_log(pr.job_dir_for(job_id), message),
                    profile_name_override=profile_name,
                    schedule_enabled_override=False,
                    browser_upload_job=upload_job,
                )
                if upload_job.is_cancelled():
                    publish_scheduler.update_item(profile_name, job_id, state="paused", last_error="用户停止了一切任务")
                    pr.write_status(pr.job_dir_for(job_id), stage="stopped", publish_schedule_state="paused")
                    self.root.after(0, lambda: self._append_probe_log(f"[脚本内定时] 已停止：{job_id}"))
                    return
                publish_scheduler.update_item(profile_name, job_id, state="published", youtube_url=url, last_error="")
                pr.write_status(
                    pr.job_dir_for(job_id),
                    publish_schedule_state="published",
                    publish_schedule_url=url,
                    publish_schedule_error="",
                )
                self.root.after(0, lambda: self._append_probe_log(f"[脚本内定时] 已发布：{job_id} {url}"))
            except Exception as exc:
                if upload_job.is_cancelled():
                    publish_scheduler.update_item(profile_name, job_id, state="paused", last_error="用户停止了一切任务")
                    pr.write_status(pr.job_dir_for(job_id), stage="stopped", publish_schedule_state="paused")
                    self.root.after(0, lambda: self._append_probe_log(f"[脚本内定时] 已停止：{job_id}"))
                    return
                publish_scheduler.update_item(
                    profile_name,
                    job_id,
                    state="retry",
                    scheduled_at=(datetime.now(zone).replace(tzinfo=None) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
                    last_error=str(exc),
                )
                pr.write_status(
                    pr.job_dir_for(job_id),
                    publish_schedule_state="retry",
                    publish_schedule_error=str(exc),
                )
                self.root.after(0, lambda exc=exc: self._append_probe_log(f"[脚本内定时] 上传失败，1 小时后重试：{exc}"))
            finally:
                self._script_upload_running = False
                if self._active_browser_upload_jobs.get(job_id) is upload_job:
                    self._active_browser_upload_jobs.pop(job_id, None)

        threading.Thread(target=worker, daemon=True).start()

    def _prompt_image_failure_choices(self):
        """Show a single, explicit choice for workers paused after image failure."""
        for row in pr.list_jobs(limit=500):
            job_id = row["job_id"]
            status = pr.load_status(job_id)
            failure = status.get("image_failure")
            if status.get("stage") != "image_decision" or not isinstance(failure, dict):
                self._image_failure_prompted.discard(job_id)
                continue
            if job_id in self._image_failure_prompted:
                continue
            self._image_failure_prompted.add(job_id)
            try:
                self._choose_image_failure_action(job_id, failure)
            except Exception as exc:
                self._image_failure_prompted.discard(job_id)
                messagebox.showerror("无法继续合成", f"无法保存图片处理选择：\n{exc}")

    def _choose_image_failure_action(self, job_id: str, failure: dict) -> None:
        available = int(failure.get("available_images") or 0)
        total = int(failure.get("total_images") or 0)
        error = str(failure.get("error") or "图片生成失败")
        answer = messagebox.askyesnocancel(
            "图片生成失败：请选择处理方式",
            f"已成功保存 {available}/{total} 张图片，但后续图片生成失败。\n\n"
            "选择“是”：循环使用已成功生成的图片，继续完成视频；后续不再调用图片 API。\n"
            "选择“否”：跳过此任务，自动开始队列中的下一个任务；本任务保留，之后可手动处理。\n"
            "选择“取消”：保持暂停。\n\n"
            f"失败原因：{error}",
        )
        if answer is True:
            pr.set_image_fallback_selection(job_id, "cycle")
            return
        if answer is False:
            path = pr.job_dir_for(job_id) / pr.IMAGE_FAILURE_DECISION_FILE
            payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if not isinstance(payload, dict):
                payload = {}
            payload["decision"] = "skip"
            payload["decided_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _choose_image_fallback(self, job_id: str, info: dict, *, title: str = "图片不完整：仅重试合成", error: str = "") -> bool:
        available = int(info.get("available_images") or 0)
        total = int(info.get("total_images") or 0)
        if available < 1:
            return False
        message = (
            f"已成功保存 {available}/{total} 张图片。\n"
            "可直接使用这些图片完成后续视频，且不会再调用图片 API。\n\n"
            "选择“是”：循环使用已有图片。\n"
            "选择“否”：从缺失位置起固定使用最后一张已生成图片。\n"
            "选择“取消”：不继续。"
        )
        if error:
            message += f"\n\n失败原因：{error}"
        answer = messagebox.askyesnocancel(title, message)
        if answer is None:
            return False
        pr.set_image_fallback_selection(job_id, "cycle" if answer else "hold_last")
        return True

    def _update_job_selection_count(self):
        if not hasattr(self, "job_selection_count_var"):
            return
        count = len(self.job_tree.selection())
        self.job_selection_count_var.set(f"已选中 {count} 个任务")

    def _on_job_select(self, _event=None):
        self._update_job_selection_count()
        ids = self._selected_job_ids()
        if ids:
            if ids[0] != self._selected_job:
                self._rendered_log_job = ""
                self._rendered_log_text = None
            self._selected_job = ids[0]
            self._update_log()
            if len(ids) == 1:
                assigned = str(pr.load_status(ids[0], include_worker=False).get("assigned_profile") or "").strip()
                if assigned and assigned != str(config.get("active_profile", "") or ""):
                    try:
                        config.load_profile(assigned)
                        config.save()
                        self.profile_var.set(assigned)
                        self._refresh_config_form()
                    except Exception:
                        pass

    def _poll_log(self):
        self._update_log()
        self.root.after(1500, self._poll_log)

    def _update_log(self):
        if not self._selected_job:
            if self._rendered_log_job == "" and self._rendered_log_text == "请选择任务":
                return
            self.log_text.configure(state=tk.NORMAL)
            self.log_text.delete("1.0", tk.END)
            self.log_text.insert(tk.END, "请在左侧选择一个任务以查看实时日志")
            self.log_text.configure(state=tk.DISABLED)
            self._rendered_log_job = ""
            self._rendered_log_text = "请选择任务"
            return
        text = pr.tail_log(self._selected_job, lines=500)
        if self._rendered_log_job == self._selected_job and self._rendered_log_text == text:
            return
        # Replacing a Tk Text widget clears its selection.  While the user is
        # selecting/copying text, keep the visible log stable and apply the
        # pending refresh on the next poll after the selection is cleared.
        if self._rendered_log_job == self._selected_job and self.log_text.tag_ranges(tk.SEL):
            return
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.insert(tk.END, text)
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.NORMAL)
        self._rendered_log_job = self._selected_job
        self._rendered_log_text = text

    def _copy_all_log(self):
        """Copy the currently displayed task log without requiring selection."""
        text = self.log_text.get("1.0", tk.END).rstrip()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update()

    def _open_selected_output_dir(self):
        """Open this task's own job folder, where its completed MP4 is kept."""
        job_id = self._require_single_selected_job("打开任务文件夹")
        if job_id is None:
            return
        job_dir = pr.job_dir_for(job_id)
        path = job_dir
        try:
            if sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            elif sys.platform == "win32":
                __import__("os").startfile(str(path))
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            messagebox.showerror("打开任务文件夹失败", str(exc))


def main(argv: list[str] | None = None):
    root = tk.Tk()
    app = PipelineGUI(root)
    arguments = argv if argv is not None else sys.argv[1:]
    if arguments:
        candidate = Path(arguments[0])
        if candidate.suffix.lower() == personal_config_package.PERSONAL_CONFIG_EXTENSION:
            root.after(0, lambda: app._import_personal_config(candidate))
    root.mainloop()


if __name__ == "__main__":
    main()
