#!/usr/bin/env python3
"""Idempotently install or uninstall AGY Floating HUD hooks in ~/.codex/hooks.json.

Preserves all existing third-party hooks (Orca, Rex, RTK, Skills Manager, etc.)
and never modifies ~/.codex/config.toml or trusted_hash entries.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any

TARGET_EVENTS = [
    "UserPromptSubmit",
    "PreToolUse",
    "PermissionRequest",
    "PostToolUse",
    "SubagentStart",
    "SubagentStop",
    "Stop",
    "Interrupt",
]

MARKERS = ("hud_tracker.py", "agy-floating-hud")


def is_hud_hook_item(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    cmd = str(item.get("command") or "")
    return any(m in cmd for m in MARKERS)


def strip_hud_entries(group_list: Any) -> list[Any]:
    if not isinstance(group_list, list):
        return []
    cleaned: list[Any] = []
    for entry in group_list:
        if not isinstance(entry, dict):
            cleaned.append(entry)
            continue
        inner = entry.get("hooks")
        if isinstance(inner, list):
            kept_inner = [h for h in inner if not is_hud_hook_item(h)]
            if kept_inner:
                new_entry = dict(entry)
                new_entry["hooks"] = kept_inner
                cleaned.append(new_entry)
        elif not is_hud_hook_item(entry):
            cleaned.append(entry)
    return cleaned


def atomic_write_json(target: Path, payload: dict[str, Any], orig_mode: int | None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".hooks_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        if orig_mode is not None:
            os.chmod(tmp_name, stat.S_IMODE(orig_mode))
        else:
            os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_hooks_file(hooks_file: Path) -> tuple[dict[str, Any] | None, int | None]:
    if not hooks_file.exists():
        return {"hooks": {}}, None
    st = hooks_file.stat()
    orig_mode = st.st_mode
    raw = hooks_file.read_text(encoding="utf-8")
    if not raw.strip():
        return {"hooks": {}}, orig_mode
    try:
        data = json.loads(raw)
    except ValueError as exc:
        sys.stderr.write(f"Warning: {hooks_file} contains invalid JSON ({exc}); skipping Codex hook update.\n")
        return None, orig_mode
    if not isinstance(data, dict):
        sys.stderr.write(f"Warning: {hooks_file} root is not a JSON object; skipping Codex hook update.\n")
        return None, orig_mode
    return data, orig_mode


def install_hooks(hooks_file: Path, tracker_path: str) -> int:
    if not hooks_file.parent.exists():
        return 0
    data, orig_mode = load_hooks_file(hooks_file)
    if data is None:
        return 0

    hooks_map = data.get("hooks")
    if not isinstance(hooks_map, dict):
        hooks_map = {}
        data["hooks"] = hooks_map

    hud_group = {
        "hooks": [
            {
                "type": "command",
                "command": f'python3 "{tracker_path}"',
                "timeout": 5,
                "statusMessage": "Syncing status to AGY Floating HUD",
            }
        ]
    }

    for event in TARGET_EVENTS:
        cleaned = strip_hud_entries(hooks_map.get(event))
        cleaned.append(hud_group)
        hooks_map[event] = cleaned

    atomic_write_json(hooks_file, data, orig_mode)
    return 0


def uninstall_hooks(hooks_file: Path) -> int:
    if not hooks_file.exists():
        return 0
    data, orig_mode = load_hooks_file(hooks_file)
    if data is None:
        return 0

    hooks_map = data.get("hooks")
    if not isinstance(hooks_map, dict):
        return 0

    changed = False
    for event in list(hooks_map.keys()):
        orig = hooks_map.get(event)
        cleaned = strip_hud_entries(orig)
        if cleaned != orig:
            changed = True
            if cleaned:
                hooks_map[event] = cleaned
            else:
                del hooks_map[event]

    if changed:
        atomic_write_json(hooks_file, data, orig_mode)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Install or uninstall AGY Floating HUD Codex hooks.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true", help="Idempotently add HUD hooks to hooks.json")
    group.add_argument("--uninstall", action="store_true", help="Remove HUD hooks from hooks.json")
    parser.add_argument(
        "--tracker",
        default=str(Path(__file__).resolve().parent / "hud_tracker.py"),
        help="Absolute path to hud_tracker.py",
    )
    parser.add_argument(
        "--hooks-file",
        default=str(Path.home() / ".codex" / "hooks.json"),
        help="Path to Codex hooks.json",
    )
    args = parser.parse_args()

    hooks_file = Path(args.hooks_file).expanduser()
    if args.install:
        return install_hooks(hooks_file, args.tracker)
    return uninstall_hooks(hooks_file)


if __name__ == "__main__":
    raise SystemExit(main())
