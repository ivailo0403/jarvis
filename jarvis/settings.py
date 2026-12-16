"""Choices made on the dashboard that must survive a restart (data/settings.json).

config.yaml holds how JARVIS is installed; this file holds what you picked while using it,
such as which brain answers. A missing or broken file just means the defaults."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FILE = "settings.json"


def load(data_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((Path(data_dir) / FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(data_dir: Path, **changes: Any) -> dict[str, Any]:
    data = {**load(data_dir), **changes}
    path = Path(data_dir) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)
    return data
