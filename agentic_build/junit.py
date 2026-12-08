"""Read JUnit XML, the one test-result format every major runner can emit."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

EXCERPT = 2000


@dataclass
class Case:
    id: str
    status: str  # passed | failed | error | skipped
    message: str = ""


@dataclass
class Results:
    cases: list[Case] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.cases)

    @property
    def failing(self) -> list[Case]:
        return [c for c in self.cases if c.status in {"failed", "error"}]

    @property
    def passing(self) -> list[Case]:
        return [c for c in self.cases if c.status == "passed"]

    @property
    def skipped(self) -> list[Case]:
        return [c for c in self.cases if c.status == "skipped"]


def read(path: str | Path) -> Results | None:
    path = Path(path)
    if not path.is_file():
        return None
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return None
    results = Results()
    for case in root.iter("testcase"):
        name = case.get("name", "")
        owner = case.get("classname") or case.get("file") or ""
        identity = f"{owner}.{name}" if owner else name
        status, message = "passed", ""
        for tag, label in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
            node = case.find(tag)
            if node is not None:
                status = label
                message = ((node.get("message") or "") + "\n" + (node.text or "")).strip()[:EXCERPT]
                break
        results.cases.append(Case(identity, status, message))
    return results
