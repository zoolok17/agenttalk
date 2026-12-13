"""Saving and loading accounts: the only place that touches the file."""
from __future__ import annotations

import json
from pathlib import Path

from ledger.accounts import Account


def load(path: Path) -> list[Account]:
    return [Account(**row) for row in json.loads(path.read_text(encoding="utf-8"))]


def save(path: Path, accounts: list[Account]) -> None:
    path.write_text(json.dumps([vars(a) for a in accounts]), encoding="utf-8")
