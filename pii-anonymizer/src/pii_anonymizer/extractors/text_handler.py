"""Plain text (.txt, .md) handler: converts to a clean anonymized ``.docx`` (one paragraph per line)."""

from __future__ import annotations

import codecs
from pathlib import Path

from ..engine import Engine
from ..models import Finding
from .base import process_units
from .docx_out import ParaUnit, write_docx

extensions = (".txt", ".md")
output_extension = ".docx"


def _decode(raw: bytes) -> str:
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def process(src: Path, dst: Path | None, engine: Engine) -> tuple[list[Finding], list[str]]:
    lines = _decode(src.read_bytes()).splitlines()
    paras = [ParaUnit(line, f"line {i + 1}") for i, line in enumerate(lines)]
    findings = process_units(paras, engine, str(src), str(dst or ""), apply=dst is not None)
    if dst is not None:
        write_docx(dst, paras)
    return findings, ["converted to .docx"]
