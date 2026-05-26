from __future__ import annotations
import os
from pathlib import Path
from typing import Any

import yaml

_config: dict = {}

DEFAULT_CONFIG_PATHS = [
    "/etc/eta-heating/config.yaml",
    str(Path(__file__).parent.parent / "config.yaml"),
]


def load_config(path: str | None = None) -> dict:
    global _config
    if path is None:
        path = os.environ.get("ETA_CONFIG")
    if path is None:
        for p in DEFAULT_CONFIG_PATHS:
            if Path(p).exists():
                path = p
                break
    if path is None:
        raise FileNotFoundError(
            f"Keine config.yaml gefunden. Setze ETA_CONFIG oder lege eine an: "
            f"{DEFAULT_CONFIG_PATHS}"
        )
    with open(path, encoding="utf-8") as f:
        _config = yaml.safe_load(f)
    return _config


def get(key: str, default: Any = None) -> Any:
    keys = key.split(".")
    d = _config
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k, default)
    return d


def set_value(key: str, value: Any) -> None:
    keys = key.split(".")
    d = _config
    for k in keys[:-1]:
        d = d.setdefault(k, {})
    d[keys[-1]] = value


def raw() -> dict:
    return _config
