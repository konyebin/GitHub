"""The anonymizer must work with no network at all: any socket use fails the test."""

import socket

import pytest

from conftest import make_docx, make_pdf, make_pptx
from pii_anonymizer import cli


def test_full_run_uses_no_network(tmp_path, monkeypatch):
    def blocked(*a, **kw):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)

    make_docx(tmp_path / "a.docx")
    make_pptx(tmp_path / "b.pptx")
    make_pdf(tmp_path / "c.pdf")
    rc = cli.main([str(tmp_path), "-q"])
    assert rc == 0
    assert sorted(p.name for p in (tmp_path / "anonymized files").iterdir()) == ["candidate1.docx", "candidate2.pptx", "candidate3.docx"]
