"""The WinSim fixtures are generic (M6 D18): the repo is public, so no fixture, scenario or golden task carries this
machine's host name, user name or a user profile path. The names are read at run time and never printed."""

from __future__ import annotations

import getpass
import ipaddress
import platform
import re
from pathlib import Path

from gavel.bench.winsim import catalogue

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "gavel" / "bench"
SCANNED = [
    *sorted((BENCH / "winsim" / "fixtures").rglob("*.json")),
    *sorted((BENCH / "winsim" / "scenarios").glob("*.yaml")),
    *sorted((BENCH / "tasks").rglob("*.yaml")),  # the bench tasks
    *sorted((ROOT / "gavel" / "study" / "golden").glob("*.yaml")),  # the golden tasks (D15)
    ROOT / "gavel" / "study" / "golden" / "SEALED.json",
    BENCH / "winsim" / "wam_catalogue.json",
    *sorted((ROOT / "tests" / "unit" / "fixtures").glob("*.json")),  # the run_once reference (Task 18)
    *sorted((ROOT / "docs" / "prereg").glob("*.yaml")),  # the pre-registrations (Task 19)
    ROOT / "docs" / "prereg" / "README.md",
]
DOCUMENTATION_NET = ipaddress.ip_network("192.0.2.0/24")  # RFC 5737 TEST-NET-1


def _local_names() -> list[str]:
    """This machine's host and user name, each only when longer than 2 characters (a short one matches anything)."""
    return [n.lower() for n in (platform.node(), getpass.getuser()) if n and len(n) > 2]


def test_fixtures_are_generic():
    names = _local_names()
    hits = []
    for path in SCANNED:
        text = path.read_text(encoding="utf-8").lower()
        if any(n in text for n in names) or "c:\\users\\" in text or "c:\\\\users\\\\" in text:
            hits.append(path.relative_to(ROOT).as_posix())
    assert not hits, f"files naming this machine's host, user or a user profile path: {hits}"  # the names stay unprinted


def test_fixtures_use_the_generic_host_user_and_addresses():
    texts = {p.name: p.read_text(encoding="utf-8") for p in sorted(catalogue.READS_DIR.glob("*.json"))}
    assert "SIMHOST\\\\simuser" in texts["scheduler_history.json"]  # the one user a fixture names, JSON-escaped
    for name, text in texts.items():
        for addr in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
            ip = ipaddress.ip_address(addr)
            assert ip in DOCUMENTATION_NET or ip.is_unspecified, (name, addr)


def test_one_fixture_per_fixture_read():
    files = {p.stem for p in catalogue.READS_DIR.glob("*.json")}
    assert files == catalogue.fixture_reads() and len(files) == 18
    for tool in sorted(files):
        assert catalogue.fixture_text(catalogue.READS_DIR / f"{tool}.json")  # each loads
