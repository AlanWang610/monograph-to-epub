"""Per-book report: invariant results and conversion statistics."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path

HARD, SOFT, INFO = "hard", "soft", "info"


@dataclass
class Check:
    name: str
    kind: str
    ok: bool
    detail: str = ""
    items: list[str] = field(default_factory=list)


@dataclass
class Report:
    slug: str
    source: str
    title: str = ""
    authors: list[str] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    epub: str = ""
    forced: bool = False

    def add(
        self, name: str, kind: str, ok: bool, detail: str = "", items: list[str] | None = None
    ) -> None:
        self.checks.append(Check(name, kind, bool(ok), detail, list(items or [])[:40]))

    @property
    def hard_failures(self) -> list[Check]:
        return [c for c in self.checks if c.kind == HARD and not c.ok]

    @property
    def soft_failures(self) -> list[Check]:
        return [c for c in self.checks if c.kind == SOFT and not c.ok]

    @property
    def passed(self) -> bool:
        return not self.hard_failures

    def to_json(self) -> str:
        def default(o):
            if is_dataclass(o):
                return asdict(o)
            if isinstance(o, Path):
                return str(o)
            if isinstance(o, set):
                return sorted(o)
            return str(o)

        data = asdict(self)
        data["passed"] = self.passed
        return json.dumps(data, ensure_ascii=False, indent=2, default=default)

    def to_markdown(self) -> str:
        mark = {True: "pass", False: "FAIL"}
        lines = [
            f"# Conversion report: {self.title or self.slug}",
            "",
            f"- **Result:** {'passed' if self.passed else 'FAILED'}"
            + (" (EPUB written anyway: `--force`)" if self.forced and not self.passed else ""),
            f"- **Source:** `{self.source}`",
            f"- **EPUB:** `{self.epub}`" if self.epub else "- **EPUB:** not written",
            f"- **Hard invariants failed:** {len(self.hard_failures)}",
            f"- **Soft invariants flagged:** {len(self.soft_failures)}",
            "",
            "## Invariants",
            "",
            "| Invariant | Kind | Result | Detail |",
            "| --- | --- | --- | --- |",
        ]
        for c in self.checks:
            if c.kind == INFO:
                continue
            detail = c.detail.replace("|", "\\|")
            lines.append(f"| {c.name} | {c.kind} | {mark[c.ok]} | {detail} |")
        for c in self.checks:
            if c.kind != INFO and not c.ok and c.items:
                lines += ["", f"### {c.name}", ""]
                lines += [f"- {item}" for item in c.items]
        info = [c for c in self.checks if c.kind == INFO]
        if info:
            lines += ["", "## Information", ""]
            for c in info:
                lines.append(f"- **{c.name}:** {c.detail}")
                lines += [f"  - {item}" for item in c.items[:12]]
        if self.warnings:
            lines += ["", "## Warnings", ""]
            lines += [f"- {w}" for w in self.warnings]
        notes = self.stats.get("note_groups") or []
        if notes:
            lines += [
                "",
                "## Notes per chapter",
                "",
                "| Chapter | Notes | Linked | By bare digits | PDF page |",
                "| --- | ---: | ---: | ---: | ---: |",
            ]
            for g in notes:
                title = str(g["section"]).replace("|", "\\|")
                lines.append(
                    f"| {title} | {g['notes']} | {g['linked']} | {g['weak_links']} | {g['first_page'] + 1} |"
                )
        parts = self.stats.get("parts") or []
        if parts:
            lines += [
                "",
                "## Parts",
                "",
                "| Part | Starts at joined page | Pages | Dropped | Printed pages | Source |",
                "| --- | ---: | ---: | ---: | --- | --- |",
            ]
            for part in parts:
                name = str(part["file"]).replace("|", "\\|")
                lines.append(
                    f"| {name} | {part['first_page']} | {part['pages']} | {part['dropped']} "
                    f"| {part['printed']} | {part['source']} |"
                )
        simple = {
            k: v
            for k, v in self.stats.items()
            if isinstance(v, int | float | str) and not isinstance(v, bool)
        }
        if simple:
            lines += ["", "## Statistics", "", "| Measure | Value |", "| --- | ---: |"]
            lines += [f"| {k.replace('_', ' ')} | {v} |" for k, v in simple.items()]
        return "\n".join(lines) + "\n"
