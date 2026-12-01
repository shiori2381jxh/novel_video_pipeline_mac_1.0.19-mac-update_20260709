"""Durable FIFO queue for YouTube Studio scheduled-upload submissions."""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from app.config import DATA_DIR


QUEUE_FILE = DATA_DIR / "youtube_schedule_queue.json"
_LOCK = threading.RLock()
_TERMINAL_STATES = {"scheduled", "failed", "cancelled"}
_BLOCKING_STATES = {"submitting", "needs_review"}


def _read() -> dict:
    with _LOCK:
        try:
            payload = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        items = payload.get("items")
        payload["items"] = items if isinstance(items, list) else []
        payload.setdefault("version", 1)
        return payload


def _write(payload: dict) -> None:
    with _LOCK:
        QUEUE_FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = QUEUE_FILE.with_name(f".{QUEUE_FILE.name}.{os.getpid()}.tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, QUEUE_FILE)


def _sort_key(item: dict) -> tuple[int, str]:
    try:
        sequence = int(item.get("sequence") or 0)
    except (TypeError, ValueError):
        sequence = 0
    return sequence, str(item.get("id") or "")


def load_items() -> list[dict]:
    """Return immutable copies ordered by their durable FIFO sequence."""
    return sorted(
        (dict(item) for item in _read()["items"] if isinstance(item, dict)),
        key=_sort_key,
    )


def enqueue(entries: list[dict]) -> list[dict]:
    """Append entries after every existing queue item, in caller order."""
    with _LOCK:
        payload = _read()
        sequence = max((_sort_key(item)[0] for item in payload["items"] if isinstance(item, dict)), default=0) + 1
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        created: list[dict] = []
        for value in entries:
            row = dict(value)
            row.update({
                "id": uuid4().hex,
                "sequence": sequence,
                "state": "queued",
                "last_error": "",
                "created_at": now,
                "updated_at": now,
            })
            payload["items"].append(row)
            created.append(dict(row))
            sequence += 1
        _write(payload)
        return created


def update_item(entry_id: str, **updates) -> dict:
    """Persist updates for one item and return its new value."""
    with _LOCK:
        payload = _read()
        for item in payload["items"]:
            if not isinstance(item, dict) or str(item.get("id") or "") != str(entry_id):
                continue
            item.update(updates)
            item["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            _write(payload)
            return dict(item)
    raise KeyError(f"YouTube schedule queue item not found: {entry_id}")


def next_pending() -> dict | None:
    """Return the earliest queued item that is safe to submit now.

    A ``needs_review`` item represents an earlier upload whose final Studio
    result is unknown.  It must remain visible for the operator, but it must
    not freeze every later, explicitly scheduled upload forever.  Only an
    active submission owns the browser and therefore blocks the queue.
    """
    for item in load_items():
        state = str(item.get("state") or "queued")
        if state in _TERMINAL_STATES:
            continue
        if state == "submitting":
            return None
        if state == "needs_review":
            continue
        if state == "queued":
            return item
        return None
    return None


def recover_interrupted(receipt_lookup: Callable[[dict], bool]) -> list[dict]:
    """Resolve submission entries left behind by an unclean GUI shutdown."""
    with _LOCK:
        payload = _read()
        changed = False
        for item in payload["items"]:
            if not isinstance(item, dict) or str(item.get("state") or "") != "submitting":
                continue
            if receipt_lookup(dict(item)):
                item.update({"state": "scheduled", "last_error": ""})
            else:
                item.update({
                    "state": "needs_review",
                    "last_error": "软件上次退出时正在向 YouTube 提交；请先到 Studio 检查，避免重复上传。",
                })
            item["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            changed = True
        if changed:
            _write(payload)
    return load_items()
