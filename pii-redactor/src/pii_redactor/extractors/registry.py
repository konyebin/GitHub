"""Maps file extensions to handlers."""

from __future__ import annotations

from types import ModuleType

from . import docx_handler, pdf_handler, pptx_handler, text_handler, xlsx_handler

HANDLERS: list[ModuleType] = [docx_handler, pptx_handler, xlsx_handler, pdf_handler, text_handler]

# Legacy binary Office formats cannot be rewritten without LibreOffice; tell the user how to proceed.
UNSUPPORTED = {
    ".ppt": "legacy PowerPoint; convert to .pptx first",
    ".doc": "legacy Word; convert to .docx first",
    ".xls": "legacy Excel; save it as .xlsx first",
    ".xlsm": "macro-enabled Excel (macros cannot be scanned); save it as .xlsx first",
    ".xlsb": "binary Excel; save it as .xlsx first",
}


def handler_for(suffix: str) -> ModuleType | None:
    suffix = suffix.lower()
    for h in HANDLERS:
        if suffix in h.extensions:
            return h
    return None


def supported_extensions() -> list[str]:
    return sorted(ext for h in HANDLERS for ext in h.extensions)
