import io

import pypdfium2 as pdfium
import pytest
import zxingcpp
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

from stamp import StampError, stamp_datamatrix

TEXT = "BGSDOC|INS-0006|2|Test|Laczenie plyt|190"


def make_pdf(path, pagesize=A4, pages=2, rotate=0):
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=pagesize)
    for number in range(pages):
        pdf.drawString(72, pagesize[1] - 72, f"Strona {number + 1}")
        pdf.showPage()
    pdf.save()
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(buffer.getvalue())))
    if rotate:
        writer.pages[0].rotate(rotate)
    with path.open("wb") as handle:
        writer.write(handle)


def decode_first_page(path):
    """Renderuje 1. stronę (tak jak ją widać) i odczytuje kody; zwraca (tekst, pozycja względna x, y)."""
    image = pdfium.PdfDocument(str(path))[0].render(scale=4).to_pil()
    results = zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.DataMatrix)
    assert results, "Na stronie nie znaleziono kodu DataMatrix"
    found = results[0]
    return found.text, found.position.top_left.x / image.width, found.position.top_left.y / image.height


def test_stamp_is_readable_in_top_right_corner(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf)
    stamp_datamatrix(pdf, TEXT, "INS-0006 v2")

    text, x, y = decode_first_page(pdf)
    assert text == TEXT
    assert x > 0.8 and y < 0.1  # prawy górny róg
    assert len(PdfReader(str(pdf)).pages) == 2  # pozostałe strony nietknięte


@pytest.mark.parametrize("pagesize, rotate", [(landscape(A4), 0), (A4, 90)])
def test_stamp_follows_visible_orientation(tmp_path, pagesize, rotate):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf, pagesize=pagesize, rotate=rotate)
    stamp_datamatrix(pdf, TEXT)

    text, x, y = decode_first_page(pdf)
    assert text == TEXT
    assert x > 0.8 and y < 0.12


def make_header_pdf(path, title, title_size=14):
    """Nagłówek jak w instrukcji P010a: tytuł na środku, po prawej pole „Formularz:”."""
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4
    pdf.setFont("Helvetica-Bold", title_size)
    pdf.drawCentredString(300, height - 60, title)
    pdf.setFont("Helvetica", 7)
    pdf.drawString(455, height - 50, "Formularz:")
    pdf.drawString(455, height - 58, "Form:")
    pdf.drawString(455, height - 75, "Strona:")
    pdf.showPage()
    pdf.save()
    path.write_bytes(buffer.getvalue())


def test_stamp_goes_left_of_formularz(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_header_pdf(pdf, "LISTA MODYFIKACJI")
    stamp_datamatrix(pdf, TEXT, "INS-0006 v2")

    text, x, y = decode_first_page(pdf)
    assert text == TEXT
    title_end = (300 + 70) / A4[0]  # tytuł ~140 pt szerokości, wyśrodkowany na x=300
    assert title_end < x < 455 / A4[0]  # między tytułem a „Formularz:”
    assert y < 0.08


def test_stamp_falls_back_to_corner_when_title_fills_gap(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_header_pdf(pdf, "W PROCESIE TECHNOLOGICZNYM PRODUKCJI", title_size=16)  # tytuł aż do „Formularz:”
    stamp_datamatrix(pdf, TEXT, "INS-0006 v2")

    text, x, y = decode_first_page(pdf)
    assert text == TEXT
    assert x > 0.85 and y < 0.03  # prawy górny róg, nad nagłówkiem


def test_non_ascii_text_is_rejected(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf)
    with pytest.raises(StampError):
        stamp_datamatrix(pdf, "Łączenie")
