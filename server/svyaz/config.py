"""Загрузка конфигурации из TOML с переопределением переменными окружения."""
from __future__ import annotations

import copy
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / "config" / "web.toml"


def _coerce(old: Any, raw: str) -> Any:
    if isinstance(old, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(old, int):
        return int(raw)
    if isinstance(old, float):
        return float(raw)
    if isinstance(old, list):
        return [x.strip() for x in raw.split(",") if x.strip()]
    return raw


@dataclass
class Config:
    data: dict = field(default_factory=dict)

    def __getitem__(self, section: str) -> dict:
        return self.data[section]

    def get(self, section: str, key: str, default: Any = None) -> Any:
        return self.data.get(section, {}).get(key, default)

    def set(self, section: str, key: str, value: Any) -> None:
        self.data.setdefault(section, {})[key] = value

    def copy(self) -> "Config":
        return Config(copy.deepcopy(self.data))


def load_config(path: str | os.PathLike | None = None, env: dict | None = None) -> Config:
    path = Path(path) if path else DEFAULT_CONFIG
    with open(path, "rb") as f:
        data = tomllib.load(f)
    env = os.environ if env is None else env
    for section, values in data.items():
        for key, old in list(values.items()):
            name = f"SVYAZ_{section.upper()}_{key.upper()}"
            if name in env:
                values[key] = _coerce(old, env[name])
    return Config(data)
