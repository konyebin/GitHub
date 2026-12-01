"""What was removed, from which file and where, shown on screen only. Nothing here is ever written to disk."""

from __future__ import annotations

import sys
from collections import Counter
from dataclasses import dataclass, field

from .models import EMAIL, LINKEDIN, NAME, PHONE, Finding
from .policy import REASON_TEXT

@dataclass
class FileResult:
    source: str
    output: str = ""
    status: str = "anonymized"  # anonymized | clean | skipped | error | dry-run
    findings: list[Finding] = field(default_factory=list)  # anonymized
    kept: list[Finding] = field(default_factory=list)  # detected but deliberately left alone
    notes: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return dict(Counter(f.category for f in self.findings))


# ------------------------------------------------------------------ console

_COLORS = {NAME: "35", EMAIL: "36", PHONE: "33", LINKEDIN: "34"}


def _c(text: str, code: str, on: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if on else text


def print_console(results: list[FileResult], show_values: bool = False, verbose: bool = True, stream=None) -> None:
    """Per-file summary. Original values are left out unless ``show_values`` (terminal scrollback is a log too)."""
    out = stream or sys.stdout
    color = hasattr(out, "isatty") and out.isatty()
    total: Counter = Counter()
    for r in results:
        head = f"{r.source}"
        if r.output:
            head += f"  ->  {r.output}"
        print(_c(head, "1", color), file=out)
        if r.status in ("skipped", "error"):
            print(f"  {r.status.upper()}: {'; '.join(r.notes)}", file=out)
            continue
        if not r.findings:
            print("  nothing found", file=out)
        elif verbose:
            for f in r.findings:
                tag = _c(f"[{f.category}]", _COLORS.get(f.category, "0"), color)
                value = f"{f.original!r}  " if show_values else ""
                print(f"  {tag:<{10 if not color else 20}} {value}@ {f.location}", file=out)
        counts = r.counts()
        if counts:
            summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
            print(f"  total {sum(counts.values())}: {summary}", file=out)
            total.update(counts)
        if r.kept:
            print(f"  kept (not anonymized): {len(r.kept)}", file=out)
            if verbose:
                for f in r.kept:
                    why = REASON_TEXT.get(f.detector, f.detector)
                    print(f"    kept {f.category.lower():<8} {f.original!r}  @ {f.location}  ({why})", file=out)
        for note in r.notes:
            print(f"  note: {note}", file=out)
        print(file=out)
    done = [r for r in results if r.status not in ("skipped", "error")]
    print(
        f"{len(done)} file(s) processed, {sum(total.values())} item(s) anonymized"
        + (f" ({', '.join(f'{k}={v}' for k, v in sorted(total.items()))})" if total else ""),
        file=out,
    )
