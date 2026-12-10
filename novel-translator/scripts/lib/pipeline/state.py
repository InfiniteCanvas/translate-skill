"""Chapter state persistence: the draft/<stem>.state.json shape version
and its load/save pair.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from lib import project


STATE_VERSION = 2



def _state_path(draft_dir: Path, file: str) -> Path:
    return draft_dir / f"{Path(file).stem}.state.json"



def load_state(draft_dir: Path, file: str) -> dict | None:
    path = _state_path(draft_dir, file)
    if not path.is_file():
        return None
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        reason = type(exc).__name__
    else:
        reason = None if isinstance(data, dict) else type(data).__name__
    if reason is not None:
        print(f"[warn] {path.name} unreadable ({reason}) - restarting chapter state")
        return None
    return data



def save_state(draft_dir: Path, file: str, state: dict) -> None:
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    project.atomic_write_text(
        _state_path(draft_dir, file),
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        newline="\n",
    )
