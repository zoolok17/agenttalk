"""The two invented projects the map step is tried on (design 8.3, test 2), and the inventories that say what a
correct map of each must find and must not claim.

How an assistant reads code cannot be unit-tested. What is tested here is that the fixtures and inventories ship and
agree with each other, so that the executed acceptance run (a fresh assistant follows the page on each fixture and its
map is compared with the inventory) has an honest answer sheet.
"""

from __future__ import annotations

import ast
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


def _py(files: dict[str, str]) -> dict[str, ast.Module]:
    return {p: ast.parse(t) for p, t in files.items() if p.endswith(".py")}


def _project_imports(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "ledger":
            found |= {f"ledger.{a.name}" if node.module == "ledger" else node.module for a in node.names}
        elif isinstance(node, ast.Import):
            found |= {a.name for a in node.names if a.name.split(".")[0] == "ledger"}
    return found


def test_the_python_fixture_keeps_every_fact_its_inventory_promises() -> None:
    files = _sources("python-ledger")
    trees = _py(files)
    assert 'ledger = "ledger.cli:main"' in files["pyproject.toml"]
    mains = [
        p for p, t in trees.items() if any(isinstance(n, ast.FunctionDef) and n.name == "main" for n in ast.walk(t))
    ]
    assert mains == ["ledger/cli.py"]
    graph = {p[:-3].replace("/", "."): _project_imports(t) for p, t in trees.items() if p.startswith("ledger/")}
    graph.pop("ledger.__init__")
    assert graph == {  # who uses whom; nothing uses legacy_export
        "ledger.cli": {"ledger.accounts", "ledger.store"},
        "ledger.store": {"ledger.accounts"},
        "ledger.accounts": set(),
        "ledger.legacy_export": set(),
    }
    names = {n.name for n in ast.walk(trees["ledger/accounts.py"]) if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    assert {"Account", "transfer"} <= names
    io = {"read_text", "write_text", "open"}  # only the store touches the file
    touching = [p for p, t in trees.items() if any(isinstance(n, ast.Attribute) and n.attr in io for n in ast.walk(t))]
    assert touching == ["ledger/store.py"]
    check = trees["checks/check_accounts.py"]
    calls = [n.func.id for n in ast.walk(check) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
    assert "transfer" in calls and any(isinstance(n, ast.Assert) for n in ast.walk(check))
    assert not re.findall(
        r"(?i)\b(auth\w*|permission\w*|role|login|http\w*|socket|sqlite3|requests)\b", " ".join(files.values())
    )


def test_the_java_fixture_keeps_every_fact_its_inventory_promises() -> None:
    files = _sources("java-shop")
    java = {p: t for p, t in files.items() if p.endswith(".java")}
    assert re.findall(r"<module>(.+?)</module>", files["pom.xml"]) == ["shop-core", "shop-orders", "shop-web"]
    declared = {
        m: re.findall(r"<dependency><artifactId>(.+?)</artifactId>", files[f"{m}/pom.xml"])
        for m in ("shop-core", "shop-orders", "shop-web")
    }
    assert declared == {"shop-core": [], "shop-orders": ["shop-core"], "shop-web": ["shop-orders"]}
    areas: dict[str, list[str]] = {}
    for path, text in java.items():
        areas.setdefault(re.search(r"(?m)^package ([\w.]+);", text).group(1), []).append(path.split("/")[0])
    assert {k: sorted(v) for k, v in areas.items()} == {
        "com.example.shop.model": ["shop-core", "shop-core"],
        "com.example.shop.orders": ["shop-orders", "shop-orders"],
        "com.example.shop.util": ["shop-core", "shop-web"],
        "com.example.shop.web": ["shop-web"],
    }
    assert "import com.example.shop.model.Order;" in next(
        t for p, t in java.items() if p.endswith("OrderController.java")
    )
    for unused in ("LegacyPricing", "OrderRules", "Text"):  # named by no file but its own
        users = [p for p, t in java.items() if re.search(rf"\b{unused}\b", t)]
        assert len(users) == 1 and users[0].endswith(f"/{unused}.java"), unused
    rules = next(t for p, t in java.items() if p.endswith("OrderRules.java"))
    service = next(t for p, t in java.items() if p.endswith("OrderService.java"))
    assert re.search(r"return order\.cents\(\) > 0;", rules)  # the second place the amount is validated
    assert "order.cents() <= 0" in service and "order.id().isBlank()" in service
    assert not re.search(
        r"(?i)\b(auth\w*|principal|role|permission\w*|user|jdbc|kafka|rabbit\w*|datasource|sql)\b",
        " ".join(files.values()),
    )


UNDECLARED_USE = (
    "- Undeclared use: `shop-web` uses `shop-core` (`Order`) without declaring it in its build file "
    "(`shop-web/pom.xml`): a known violation."
)


def test_the_java_fixture_uses_shop_core_from_shop_web_undeclared_as_its_inventory_says() -> None:
    """#1060: shop-web imports shop-core's Order, and its build file declares only shop-orders. The inventory finds
    that use as a known violation, and still says a map must not claim that shop-web declares shop-core."""
    sections = _sections("java-shop")
    assert UNDECLARED_USE in sections["Must find"]
    assert "- That `shop-web` depends on `shop-core` directly (it does not declare it)." in sections["Must not claim"]
    files = _sources("java-shop")
    assert re.search(r"(?m)^public record Order\b", files["shop-core/src/main/java/com/example/shop/model/Order.java"])
    controller = files["shop-web/src/main/java/com/example/shop/web/OrderController.java"]
    assert re.search(r"(?m)^import com\.example\.shop\.model\.Order;$", controller)  # the use
    declared = re.findall(r"(?s)<dependency>(.*?)</dependency>", files["shop-web/pom.xml"])
    assert declared and not [d for d in declared if "shop-core" in d]  # undeclared
