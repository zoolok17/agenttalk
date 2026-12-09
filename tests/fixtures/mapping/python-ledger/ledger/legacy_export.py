"""Plain-text export of balances."""


def export_csv(rows: list[tuple[str, int]]) -> str:
    return ";".join(f"{owner},{balance}" for owner, balance in rows)
