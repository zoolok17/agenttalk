from ledger.accounts import Account, transfer


def check_transfer_moves_money() -> None:
    a, b = Account("a", 5), Account("b")
    transfer(a, b, 3)
    assert (a.balance, b.balance) == (2, 3)
