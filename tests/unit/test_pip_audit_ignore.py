"""Supply-chain triage guards (M7 S3, ADR-006): the ignore list must match a recorded pip-audit run.

The fixture ``tests/fixtures/pip_audit_recorded.json`` is a trimmed pip-audit run of the lock
(no ignores). Re-record it (network) on any lock change; these tests need no network.
"""

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
AUDIT_IGNORE = ROOT / ".pip-audit-ignore"
RECORDED = ROOT / "tests" / "fixtures" / "pip_audit_recorded.json"


def _recorded() -> dict[str, Any]:
    return json.loads(RECORDED.read_text())


def _entries() -> list[tuple[str, str]]:
    out = []
    for line in AUDIT_IGNORE.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        vuln_id, _, package = (p.strip() for p in line.partition("#"))
        out.append((vuln_id, package))
    return out


def _lock_versions() -> dict[str, str]:
    text = (ROOT / "requirements.lock").read_text()
    return {m[1].lower(): m[2] for m in re.finditer(r"^([A-Za-z0-9_.-]+)==(\S+) \\$", text, re.M)}


def test_every_ignored_id_still_reported() -> None:
    packages = _recorded()["packages"]
    for vuln_id, package in _entries():
        assert package in packages, f"{vuln_id}: {package} not in the recorded audit (stale)"
        reported = {i for group in packages[package]["vulns"] for i in group}
        assert vuln_id in reported, f"{vuln_id} no longer reported for {package}: delete it"


def test_every_recorded_vuln_is_covered() -> None:
    ignored = {vuln_id for vuln_id, _ in _entries()}
    for package, info in _recorded()["packages"].items():
        for group in info["vulns"]:
            assert ignored & set(group), f"{package}: {group} is not ignored (fix or triage it)"


def test_recorded_versions_match_the_lock() -> None:
    lock = _lock_versions()
    for package, info in _recorded()["packages"].items():
        assert lock.get(package) == info["version"], (
            f"{package}: lock has {lock.get(package)}, fixture has {info['version']}"
        )


def test_triage_has_a_future_expiry() -> None:
    text = AUDIT_IGNORE.read_text()
    match = re.search(r"^# Expiry: re-triage by (\d{4}-\d{2}-\d{2})\b", text, re.M)
    assert match, "missing '# Expiry: re-triage by YYYY-MM-DD' line"
    assert date.fromisoformat(match[1]) > date.fromisoformat(_recorded()["recorded"])
