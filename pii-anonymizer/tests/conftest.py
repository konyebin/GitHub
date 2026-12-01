"""Shared fixtures. All PII below is fake and exists only to test anonymization."""

from __future__ import annotations

import pytest

# Strings that must never survive anonymization (fake data).
FAKE_PII = [
    "Xiomara",
    "Quispe",
    "Adeyemi",
    "Olusegun",
    "xq@example.com",
    "010-9999",
    "xiomara-quispe-77",
    "Priya",
    "Ramanathan",
]


@pytest.fixture(autouse=True)
def isolated_rules(tmp_path, monkeypatch):
    """Never touch the real rules file or the real "anonymized files" folder during tests."""
    monkeypatch.setenv("PII_ANONYMIZER_RULES", str(tmp_path / "rules" / "allowlist.txt"))
    monkeypatch.setenv("PII_ANONYMIZER_OUT", str(tmp_path / "anonymized files"))  # never write into the real folder
    monkeypatch.setenv("PII_ANONYMIZER_ENV", str(tmp_path / "no-settings.env"))  # ignore the real .env
    monkeypatch.delenv("PII_ANONYMIZER_INPUT", raising=False)


@pytest.fixture(scope="session")
def engine():
    from pii_anonymizer.engine import Engine

    return Engine(use_ner=True)


def docx_text(source) -> str:
    """All paragraph text of a .docx given as a path or raw bytes."""
    import io

    import docx

    return "\n".join(p.text for p in docx.Document(io.BytesIO(source) if isinstance(source, bytes) else str(source)).paragraphs)


def make_docx(path):
    import docx
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    d = docx.Document()
    d.core_properties.author = "Olusegun Adeyemi"
    d.core_properties.last_modified_by = "Olusegun Adeyemi"
    d.core_properties.title = "Report for Xiomara Quispe"

    p = d.add_paragraph()
    p.add_run("Contact Xiomara ").bold = True  # name split across runs with different formatting
    p.add_run("Quispe at xq@")
    p.add_run("example.com or (555) 010-9999.").italic = True

    d.add_paragraph("Nothing sensitive in this sentence about quarterly planning.")

    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Reviewer: Priya Ramanathan"
    table.cell(0, 1).text = "LinkedIn: https://www.linkedin.com/in/xiomara-quispe-77"

    d.sections[0].header.paragraphs[0].text = "Prepared by Olusegun Adeyemi"
    d.sections[0].footer.paragraphs[0].text = "xq@example.com"

    # hyperlink with a mailto target (PII lives in the relationship part, not the text)
    hp = d.add_paragraph("Write to ")
    rid = d.part.relate_to("mailto:xq@example.com", RT.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), rid)
    run = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "our team"
    run.append(t)
    link.append(run)
    hp._p.append(link)

    d.save(str(path))


def make_pptx(path):
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    prs.core_properties.author = "Olusegun Adeyemi"
    s = prs.slides.add_slide(prs.slide_layouts[5])
    s.shapes.title.text = "Quarterly update"
    box = s.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1))
    tf = box.text_frame
    tf.text = "Presenter: "
    run = tf.paragraphs[0].add_run()
    run.text = "Xiomara Quispe"
    run.font.bold = True
    tf.add_paragraph().text = "Call (555) 010-9999 or mail xq@example.com"
    run = tf.add_paragraph().add_run()
    run.text = "Profile"
    run.hyperlink.address = "https://www.linkedin.com/in/xiomara-quispe-77"
    s.notes_slide.notes_text_frame.text = "Remember to thank Priya Ramanathan."
    tbl = s.shapes.add_table(1, 1, Inches(1), Inches(4), Inches(4), Inches(1)).table
    tbl.cell(0, 0).text = "Owner: Olusegun Adeyemi"
    prs.save(str(path))


def make_pdf(path):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Contact Xiomara Quispe at xq@example.com", fontsize=12)
    page.insert_text((72, 130), "Phone (555) 010-9999", fontsize=12)
    page.insert_text((72, 160), "Reviewer: Priya Ramanathan", fontsize=12)
    page.insert_text((72, 190), "The quarterly planning meeting is on schedule.", fontsize=12)
    page.insert_link(
        {"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 90, 300, 105), "uri": "mailto:xq@example.com"}
    )
    doc.set_metadata({"author": "Olusegun Adeyemi", "title": "Notes for Xiomara Quispe"})
    doc.save(str(path))


def make_xlsx(path):
    """Multi-sheet workbook with PII in cells, a hidden sheet, a phone typed as a number, formulas, comments,
    headers, hyperlinks, a sheet named after a person and document properties."""
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.workbook.defined_name import DefinedName

    wb = openpyxl.Workbook()
    wb.properties.creator = "Olusegun Adeyemi"
    wb.properties.lastModifiedBy = "Olusegun Adeyemi"
    wb.properties.title = "Roster for Xiomara Quispe"

    ws = wb.active
    ws.title = "Roster"
    ws.append(["Name", "Email", "Phone", "Notes"])
    ws.append(["Xiomara Quispe", "xq@example.com", 5550109999, "Great fit"])
    ws.append(["Priya Ramanathan", "xq@example.com", "(555) 010-9999", "Call Olusegun Adeyemi back"])
    ws["D2"].comment = Comment("Spoke with Priya Ramanathan", "Olusegun Adeyemi")
    ws["B3"].hyperlink = "mailto:xq@example.com"
    ws["E2"] = '="Hello " & "Xiomara Quispe"'
    ws["E3"] = "=SUM(1,2)"
    ws.oddHeader.center.text = "Prepared for Xiomara Quispe"

    other = wb.create_sheet("Summary")
    other["A1"] = "Total candidates"
    other["B1"] = 2
    other["A2"] = "Owner: Olusegun Adeyemi"
    other["B2"] = "=Roster!A2"
    other["C2"] = "=COUNTA(Roster!A2:A3)"

    hidden = wb.create_sheet("Hidden")
    hidden.sheet_state = "hidden"
    hidden["A1"] = "Reach Priya Ramanathan on xq@example.com"

    named = wb.create_sheet("Xiomara Quispe")
    named["A1"] = "personal tab"
    named["B1"] = "=Roster!B2"
    other["D1"] = "='Xiomara Quispe'!A1"
    wb.defined_names["tab"] = DefinedName("tab", attr_text="'Xiomara Quispe'!$A$1")
    wb.save(path)


def xlsx_all_text(path) -> str:
    """Every text node and attribute value of every XML part in an .xlsx (for 'nothing leaked' checks)."""
    import zipfile

    from lxml import etree

    out = []
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if name.endswith((".xml", ".rels", ".vml")):
                root = etree.fromstring(z.read(name))
                for el in root.iter():
                    if isinstance(el.tag, str):
                        out.append(el.text or "")
                        out.extend(el.attrib.values())
            out.append(name)
    return "\n".join(out)
