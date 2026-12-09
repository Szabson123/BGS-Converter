import io
import json
import os

import pytest
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

os.environ.setdefault("CONVERTER_API_KEY", "test-key")

from fastapi.testclient import TestClient  # noqa: E402

import footer  # noqa: E402
import main  # noqa: E402
from footer import Entry, add_approval_footer  # noqa: E402
from stamp import StampError  # noqa: E402

TITLE = "INS-0010 v2"
ENTRIES = [
    Entry("Opracowanie", "Jan Kowalski", "08.12.2026"),
    Entry("Engineering", "Łukasz Żółć", "09.12.2026"),
    Entry("Production", "Anna Nowak-Wiśniewska", "10.12.2026"),
]


def make_pdf(path=None, pagesize=A4, pages=2, sheet_footer_y=None, fill_to=None):
    """Strony testowe; sheet_footer_y – „stopka z Excela” na tej wysokości, fill_to – szary blok do tej wysokości."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=pagesize)
    for number in range(pages):
        pdf.drawString(72, pagesize[1] - 72, f"Strona {number + 1}")
        if sheet_footer_y is not None:
            pdf.drawString(72, sheet_footer_y, "Data: 17.10.2024r.   Opracowala: G. J.")
        if fill_to is not None:
            pdf.setFillColorRGB(0.5, 0.5, 0.5)
            pdf.rect(0, fill_to, pagesize[0], pagesize[1] - fill_to - 100, stroke=0, fill=1)
            pdf.setFillColorRGB(0, 0, 0)
        pdf.showPage()
    pdf.save()
    if path:
        path.write_bytes(buffer.getvalue())
    return buffer.getvalue()


def footer_ys(page):
    """Wysokości (y linii bazowej) napisów tabelki zatwierdzeń na stronie."""
    found = []

    def visit(text, cm, tm, font_dict, font_size):
        if any(word in text for word in ("Kowalski", "ZATWIERDZONO", "INS-0010")):
            found.append(tm[5])

    page.extract_text(visitor_text=visit)
    return found


def test_table_on_every_page_with_polish_letters(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, pages=3)
    add_approval_footer(pdf, TITLE, ENTRIES)

    reader = PdfReader(str(pdf))
    assert len(reader.pages) == 3
    for page in reader.pages:
        text = page.extract_text()
        for expected in ("INS-0010 v2", "ENGINEERING", "Łukasz Żółć", "Nowak-Wiśniewska", "10.12.2026"):
            assert expected in text
        ys = footer_ys(page)
        assert ys and max(ys) < 45  # na dole strony


def test_table_goes_just_above_sheet_footer(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, sheet_footer_y=12)
    add_approval_footer(pdf, TITLE, ENTRIES)

    page = PdfReader(str(pdf)).pages[0]
    ys = footer_ys(page)
    assert ys and 12 + 10 < min(ys) < 70  # nad stopką arkusza (bez nachodzenia), ale wciąż przy dole
    assert "Data: 17.10.2024r." in page.extract_text()


def test_table_falls_back_to_bottom_when_page_is_full(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, pages=1, fill_to=5)
    add_approval_footer(pdf, TITLE, ENTRIES)

    ys = footer_ys(PdfReader(str(pdf)).pages[0])
    assert ys and min(ys) < 30


def test_long_name_in_narrow_page_is_shortened(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, pagesize=(420, 595), pages=1)  # A5
    long_name = "Bardzo Długie Imię i Nazwisko Kogoś Naprawdę Ważnego"
    add_approval_footer(pdf, TITLE, ENTRIES + [Entry("Quality", long_name, "11.12.2026")])
    text = PdfReader(str(pdf)).pages[0].extract_text()
    assert "QUALITY" in text and long_name not in text and "…" in text


def test_table_landscape(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, pagesize=landscape(A4), pages=1)
    add_approval_footer(pdf, TITLE, ENTRIES)
    assert "Łukasz Żółć" in PdfReader(str(pdf)).pages[0].extract_text()


def test_without_ttf_falls_back_to_ascii(tmp_path, monkeypatch):
    monkeypatch.setattr(footer, "footer_fonts", lambda configured="": footer.FALLBACK_FONTS)
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, pages=1)
    add_approval_footer(pdf, TITLE, ENTRIES)
    assert "Lukasz Zolc" in PdfReader(str(pdf)).pages[0].extract_text()


@pytest.mark.parametrize("entries", [[], [Entry("", "Jan", "")], [Entry("A", "B\nC", "")], ENTRIES * 3])
def test_rejects_invalid_entries(tmp_path, entries):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, pages=1)
    with pytest.raises(StampError):
        add_approval_footer(pdf, TITLE, entries)


KEY = {"X-Api-Key": main.settings.api_key}
ENTRIES_JSON = json.dumps([e.__dict__ for e in ENTRIES], ensure_ascii=False)


def post_footer(client, headers=KEY, entries=ENTRIES_JSON, content=None):
    return client.post("/footer", headers=headers, data={"title": TITLE, "entries": entries},
                       files={"file": ("document.pdf", content or make_pdf(), "application/pdf")})


def test_footer_endpoint_returns_pdf():
    with TestClient(main.app) as client:
        response = post_footer(client)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert "Łukasz Żółć" in PdfReader(io.BytesIO(response.content)).pages[0].extract_text()


@pytest.mark.parametrize("kwargs, code", [
    ({"headers": {"X-Api-Key": "zly"}}, 401),
    ({"content": b"to nie pdf"}, 400),
    ({"entries": "nie json"}, 400),
    ({"entries": '{"label": "x"}'}, 400),
    ({"entries": "[]"}, 400),
])
def test_footer_endpoint_rejects(kwargs, code):
    with TestClient(main.app) as client:
        assert post_footer(client, **kwargs).status_code == code
