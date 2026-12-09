"""The rules of an account."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Account:
    owner: str
    balance: int = 0


def transfer(source: Account, target: Account, amount: int) -> None:
    if amount <= 0 or source.balance < amount:
        raise ValueError("the transfer is not possible")
    source.balance -= amount
    target.balance += amount
