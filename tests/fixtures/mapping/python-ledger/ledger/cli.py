"""The command line: the one entry point."""
from __future__ import annotations

import sys
from pathlib import Path

from ledger import accounts, store


def main(argv: list[str] | None = None) -> int:
    path, source, target, amount = (argv or sys.argv[1:])[:4]
    book = {a.owner: a for a in store.load(Path(path))}
    accounts.transfer(book[source], book[target], int(amount))
    store.save(Path(path), list(book.values()))
    return 0
