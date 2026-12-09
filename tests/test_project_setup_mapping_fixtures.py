"""The two invented projects the map step is tried on (design 8.3, test 2), and the inventories that say what a
correct map of each must find and must not claim.

How an assistant reads code cannot be unit-tested. What is tested here is that the fixtures and inventories ship and
agree with each other, so that the executed acceptance run (a fresh assistant follows the page on each fixture and its
map is compared with the inventory) has an honest answer sheet.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MAPPING = ROOT / "tests" / "fixtures" / "mapping"
NAMES = ("python-ledger", "java-shop")
SUFFIXES = (".py", ".java", ".xml", ".toml")


def _sections(name: str) -> dict[str, list[str]]:
    text = (MAPPING / f"{name}.inventory.md").read_text(encoding="utf-8")
    parts = re.findall(r"^## ([^\n]+)\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    found = {title: body.strip().splitlines() for title, body in parts}
    assert set(found) == {"Must find", "Must not claim"}, name
    return found


def _paths(lines: list[str]) -> list[str]:
    tokens = re.findall(r"`([^`]+)`", " ".join(lines))
    return [t for t in tokens if "*" not in t and ("/" in t or t.endswith(SUFFIXES))]


def _sources(name: str) -> dict[str, str]:
    return {
        p.relative_to(MAPPING / name).as_posix(): p.read_text(encoding="utf-8")
        for p in (MAPPING / name).rglob("*")
        if p.is_file()
    }


def test_the_fixtures_and_their_inventories_are_part_of_the_source_distribution() -> None:
    assert '"/tests",' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for name in NAMES:
        assert (MAPPING / name).is_dir() and len(_sources(name)) >= 6, name
        assert all(len(lines) >= 4 for lines in _sections(name).values()), name


@pytest.mark.parametrize("name", NAMES)
def test_every_path_the_inventory_says_to_find_exists_and_every_path_it_says_not_to_claim_does_not(name) -> None:
    sections = _sections(name)
    files = _sources(name)
    for path in _paths(sections["Must find"]):
        assert path in files, f"{name}: the inventory says to find {path}, which the fixture lacks"
    for path in _paths([ln for ln in sections["Must not claim"] if "does not exist" in ln]):
        assert path not in files, f"{name}: the inventory says {path} does not exist, but it does"
    assert not [p for p in files if re.search(r"(^|/)test_[^/]*\.py$", p)], "pytest must not collect the fixture"


def test_the_python_fixture_has_one_entry_point_dead_code_and_no_web_layer() -> None:
    files = _sources("python-ledger")
    assert 'ledger = "ledger.cli:main"' in files["pyproject.toml"]
    assert [p for p, t in files.items() if "def main(" in t] == ["ledger/cli.py"]
    others = " ".join(t for p, t in files.items() if p != "ledger/legacy_export.py")
    assert "legacy_export" not in others and "export_csv" not in others
    assert "ledger.accounts" not in files["ledger/accounts.py"] and "ledger/web.py" not in files


def test_the_java_fixture_plants_dead_code_a_repeated_package_and_two_places_for_validation() -> None:
    files = _sources("java-shop")
    assert re.findall(r"<module>(.+?)</module>", files["pom.xml"]) == ["shop-core", "shop-orders", "shop-web"]
    assert "shop-core" in files["shop-orders/pom.xml"] and "shop-core" not in files["shop-web/pom.xml"]
    assert "shop-orders" in files["shop-web/pom.xml"] and "shop-orders" not in files["shop-core/pom.xml"]
    dead = "shop-orders/src/main/java/com/example/shop/orders/LegacyPricing.java"
    assert dead in files and not [p for p, t in files.items() if p != dead and "LegacyPricing" in t]
    util = [p.split("/")[0] for p, t in files.items() if "package com.example.shop.util;" in t]
    assert sorted(util) == ["shop-core", "shop-web"]
    checks = [p for p, t in files.items() if p.endswith(".java") and ("isValid" in t or "invalid order" in t)]
    assert sorted(p.split("/")[0] for p in checks) == ["shop-core", "shop-orders"]
