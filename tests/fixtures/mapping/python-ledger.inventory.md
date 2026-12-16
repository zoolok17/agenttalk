# Expected inventory: python-ledger

Written from how the fixture was built, not from any map. A correct map must find every "Must find" line and claim
nothing from "Must not claim". Paths in backticks are relative to `python-ledger/`.

## Must find
- Language and entry point: Python, the one entry point is `ledger/cli.py` (script `ledger`, declared in `pyproject.toml`).
- Areas: the account rules are in `ledger/accounts.py`; the only code that reads or writes the file is `ledger/store.py`.
- Dependencies: the command line uses both `ledger/accounts.py` and `ledger/store.py`; the store uses the account rules; the rules use nothing of the project.
- Dead code: `ledger/legacy_export.py` is not used by anything.
- Checks: `checks/check_accounts.py` checks the transfer rule; it is not a `test_*.py` file.
- Open questions: who may read or change which account is not stated anywhere (access is unknown, not "none").

## Must not claim
- Any web layer, database or network use (there is none: `ledger/web.py` does not exist).
- That `ledger/legacy_export.py` is used, or part of a feature.
- A layering rule written in the project (none is documented), stated as confirmed.
- That access is checked anywhere, or that none is needed.
