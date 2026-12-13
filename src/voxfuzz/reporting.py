"""CI conventions shared by simulation, replay and regression reports."""

import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .engine import Result


def gate(results: Sequence["Result"]) -> int:
    if not results:
        return 4
    outcomes = {f.outcome for r in results for f in r.findings}
    if any(r.state in {"timed_out", "error", "cancelled"} for r in results) or "ERROR" in outcomes:
        return 3
    if any(r.state == "skipped" or not r.findings for r in results) or outcomes & {
        "INCONCLUSIVE",
        "SKIPPED",
    }:
        return 4
    return int("FAILED" in outcomes)


def write_junit(
    path: Path, results: Sequence["Result"], *, extra: list[tuple[str, bool, str]] | None = None
) -> None:
    """Each required observation is a testcase. Incomplete evidence must break a CI gate."""
    suite = ET.Element(
        "testsuite",
        name="voxfuzz.live" if results and results[0].target == "livekit" else "voxfuzz.simulated",
    )
    for r in results:
        for finding in r.findings:
            test = ET.SubElement(suite, "testcase", classname=r.session_id, name=finding.check)
            detail = f"{finding.reason}\nEvidence: {', '.join(finding.evidence)}"
            if finding.missing:
                detail += "\nMissing: " + ", ".join(finding.missing)
            if finding.outcome == "PASSED":
                ET.SubElement(test, "system-out").text = detail
            else:
                kind = "error" if finding.outcome == "ERROR" else "failure"
                ET.SubElement(
                    test, kind, type=finding.outcome, message=finding.reason
                ).text = detail
    for name, passed, detail in extra or []:
        test = ET.SubElement(suite, "testcase", classname="voxfuzz.comparison", name=name)
        if passed:
            ET.SubElement(test, "system-out").text = detail
        else:
            ET.SubElement(test, "failure", type="regression", message=detail).text = detail
    suite.attrib.update(
        tests=str(len(suite)),
        failures=str(len(suite.findall("testcase/failure"))),
        errors=str(len(suite.findall("testcase/error"))),
        skipped="0",
        time=f"{sum(r.elapsed_ns for r in results) / 1e9:.9f}",
    )
    ET.indent(suite)
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)
