"""Validate an EPUB with EPUBCheck (bundled jar, needs Java)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class EpubcheckResult:
    ran: bool = False
    version: str = ""
    fatals: int = 0
    errors: int = 0
    warnings: int = 0
    messages: list[str] = field(default_factory=list)
    problem: str = ""  # why it could not run


def _jar() -> Path | None:
    try:
        from epubcheck import const

        jar = Path(const.EPUBCHECK)
        return jar if jar.exists() else None
    except Exception:
        return None


def run_epubcheck(epub: Path) -> EpubcheckResult:
    res = EpubcheckResult()
    jar = _jar()
    java = shutil.which("java")
    if jar is None:
        res.problem = "EPUBCheck jar not found (pip package 'epubcheck')"
        return res
    if java is None:
        res.problem = "Java not found on PATH; EPUBCheck needs it"
        return res
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "report.json"
        proc = subprocess.run(
            [java, "-jar", str(jar), str(epub), "--json", str(out)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if not out.exists():
            res.problem = (
                f"EPUBCheck produced no report (exit {proc.returncode}): {proc.stderr[-400:]}"
            )
            return res
        data = json.loads(out.read_text(encoding="utf-8"))
    res.ran = True
    res.version = str(data.get("checker", {}).get("checkerVersion", ""))
    for msg in data.get("messages", []):
        sev = msg.get("severity", "")
        if sev == "FATAL":
            res.fatals += 1
        elif sev == "ERROR":
            res.errors += 1
        elif sev == "WARNING":
            res.warnings += 1
        else:
            continue
        loc = (msg.get("locations") or [{}])[0]
        where = f"{loc.get('path', '')}:{loc.get('line', '')}" if loc.get("path") else ""
        if len(res.messages) < 40:
            res.messages.append(
                f"{sev} {msg.get('ID', '')} {where} {msg.get('message', '')}".strip()
            )
    return res
