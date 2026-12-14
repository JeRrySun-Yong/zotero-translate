#!/usr/bin/env python3
"""Generate a secret-safe Markdown regression summary for smoke evaluations.

Reads optional pytest JUnit XML results and any ``report.json`` task artifacts
produced under ``--search-root``, redacts potential credential patterns, and
writes a structured Markdown report to ``$GITHUB_STEP_SUMMARY`` (or stdout).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
    re.compile(r"(OPENAI_API_KEY\s*=\s*)(\S+)"),
)


def redact_secrets(text: str) -> str:
    """Scrub API keys or bearer tokens from any diagnostic text."""
    if not text:
        return text
    cleaned = text
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if api_key:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    cleaned = _SECRET_PATTERNS[0].sub("sk-[REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[1].sub("Bearer [REDACTED]", cleaned)
    cleaned = _SECRET_PATTERNS[2].sub(r"\1[REDACTED]", cleaned)
    return cleaned


def parse_junit_xml(path: Path) -> dict | None:
    """Extract summary counts and testcase statuses from a JUnit XML file."""
    if not path.is_file():
        return None
    tree = ET.parse(path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    total_tests = 0
    failures = 0
    errors = 0
    skipped = 0
    total_time = 0.0
    cases: list[dict] = []

    for suite in suites:
        total_tests += int(suite.attrib.get("tests", 0))
        failures += int(suite.attrib.get("failures", 0))
        errors += int(suite.attrib.get("errors", 0))
        skipped += int(suite.attrib.get("skipped", 0))
        total_time += float(suite.attrib.get("time", 0.0) or 0.0)
        for case in suite.findall("testcase"):
            status = "passed"
            detail = ""
            for tag, label in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
                elem = case.find(tag)
                if elem is not None:
                    status = label
                    detail = elem.attrib.get("message") or (elem.text or "").strip()
                    break
            cases.append(
                {
                    "name": case.attrib.get("name", "unknown"),
                    "classname": case.attrib.get("classname", ""),
                    "time": float(case.attrib.get("time", 0.0) or 0.0),
                    "status": status,
                    "detail": redact_secrets(detail[:300]),
                }
            )

    return {
        "tests": total_tests,
        "failures": failures,
        "errors": errors,
        "skipped": skipped,
        "time": round(total_time, 2),
        "cases": cases,
    }


def collect_task_reports(search_root: Path) -> list[dict]:
    """Find and summarize safe metadata from ``report.json`` files."""
    if not search_root.is_dir():
        return []
    reports: list[dict] = []
    for report_path in sorted(search_root.rglob("report.json")):
        # Skip per-attempt copies when the top-level task report.json is present
        if report_path.parent.parent.name == "attempts":
            continue
        try:
            data = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        model_info = data.get("model") or {}
        endpoints = model_info.get("endpoints") or {}
        reports.append(
            {
                "state": data.get("state", "unknown"),
                "failure_category": data.get("failure_category"),
                "error": redact_secrets(str(data.get("error") or "")),
                "total_seconds": data.get("total_seconds"),
                "requests": model_info.get("requests"),
                "cache_hits": model_info.get("cache_hits"),
                "retries": model_info.get("retries"),
                "timeouts": model_info.get("timeouts"),
                "failed_batches_count": len(data.get("failed_batches") or []),
                "endpoints": {
                    name: {
                        "model": ep.get("model"),
                        "requests": ep.get("requests"),
                        "timeouts": ep.get("timeouts"),
                        "max_in_flight": ep.get("max_in_flight"),
                    }
                    for name, ep in endpoints.items()
                },
                "stages": [
                    {"stage": s.get("stage"), "seconds": s.get("seconds")}
                    for s in (data.get("stages") or [])
                ],
            }
        )
    return reports


def render_markdown(
    *,
    primary_model: str,
    secondary_model: str,
    pytest_exit_code: int | None,
    junit: dict | None,
    reports: list[dict],
) -> str:
    """Build a structured Markdown summary suitable for ``GITHUB_STEP_SUMMARY``."""
    passed = pytest_exit_code == 0 if pytest_exit_code is not None else None
    badge = "PASS" if passed is True else ("FAIL" if passed is False else "UNKNOWN")
    lines = [
        f"## Real-Model Smoke Evaluation ({badge})",
        "",
        "| Setting | Value |",
        "|---|---|",
        f"| Primary Model (`flash`) | `{primary_model}` |",
        f"| Secondary Model (`argon`) | `{secondary_model}` |",
        f"| Pytest Exit Code | `{pytest_exit_code if pytest_exit_code is not None else 'n/a'}` |",
    ]

    if junit is not None:
        lines.extend(
            [
                f"| Tests / Failures / Errors / Skipped | "
                f"`{junit['tests']}` / `{junit['failures']}` / `{junit['errors']}` / `{junit['skipped']}` |",
                f"| Pytest Duration | `{junit['time']}s` |",
            ]
        )
        if junit["cases"]:
            lines.extend(["", "### Test Cases", "", "| Test | Status | Duration | Notes |", "|---|---|---|---|"])
            for case in junit["cases"]:
                note = case["detail"].replace("\n", " ").replace("|", "\\|") if case["detail"] else "-"
                lines.append(
                    f"| `{case['name']}` | `{case['status']}` | `{case['time']:.2f}s` | {note} |"
                )

    if reports:
        lines.extend(["", "### Pipeline Task Reports"])
        for idx, rep in enumerate(reports, start=1):
            lines.extend(
                [
                    "",
                    f"#### Task Report #{idx}",
                    "",
                    "| Metric | Value |",
                    "|---|---|",
                    f"| State | `{rep['state']}` |",
                    f"| Total Seconds | `{rep['total_seconds']}` |",
                    f"| Model Requests / Cache Hits | `{rep['requests']}` / `{rep['cache_hits']}` |",
                    f"| Retries / Timeouts | `{rep['retries']}` / `{rep['timeouts']}` |",
                    f"| Failed Batches | `{rep['failed_batches_count']}` |",
                ]
            )
            if rep["error"]:
                lines.append(f"| Error (redacted) | `{rep['error'].replace('`', '')}` |")
            if rep["endpoints"]:
                lines.extend(["", "| Endpoint Role | Model | Requests | Timeouts | Max In-Flight |", "|---|---|---|---|---|"])
                for role, ep in rep["endpoints"].items():
                    lines.append(
                        f"| `{role}` | `{ep['model']}` | `{ep['requests']}` | `{ep['timeouts']}` | `{ep['max_in_flight']}` |"
                    )
            if rep["stages"]:
                lines.extend(["", "| Stage | Seconds |", "|---|---|"])
                for stage in rep["stages"]:
                    lines.append(f"| `{stage['stage']}` | `{stage['seconds']}` |")
    else:
        lines.extend(["", "_No `report.json` task artifacts were found under the search root._"])

    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--junit-xml", type=Path, default=None)
    parser.add_argument("--search-root", type=Path, default=None)
    parser.add_argument("--pytest-exit-code", type=int, default=None)
    parser.add_argument("--primary-model", default=os.environ.get("SMOKE_PRIMARY_MODEL", "gpt-5-mini"))
    parser.add_argument("--secondary-model", default=os.environ.get("SMOKE_SECONDARY_MODEL", "gpt-5"))
    parser.add_argument("--summary-file", type=Path, default=None)
    args = parser.parse_args(argv)

    junit = parse_junit_xml(args.junit_xml) if args.junit_xml else None
    reports = collect_task_reports(args.search_root) if args.search_root else []
    markdown = render_markdown(
        primary_model=args.primary_model,
        secondary_model=args.secondary_model,
        pytest_exit_code=args.pytest_exit_code,
        junit=junit,
        reports=reports,
    )

    summary_target = args.summary_file
    if summary_target is None and os.environ.get("GITHUB_STEP_SUMMARY"):
        summary_target = Path(os.environ["GITHUB_STEP_SUMMARY"])

    if summary_target is not None:
        summary_target.parent.mkdir(parents=True, exist_ok=True)
        with summary_target.open("a", encoding="utf-8") as handle:
            handle.write(markdown + "\n")
    else:
        print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
