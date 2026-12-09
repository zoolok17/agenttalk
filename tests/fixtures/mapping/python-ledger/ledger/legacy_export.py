"""Planted dead code: nothing imports this module."""


def export_csv(rows: list[tuple[str, int]]) -> str:
    return ";".join(f"{owner},{balance}" for owner, balance in rows)
