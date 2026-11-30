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


def test_non_ascii_text_is_rejected(tmp_path):
    pdf = tmp_path / "doc.pdf"
    make_pdf(pdf)
    with pytest.raises(StampError):
        stamp_datamatrix(pdf, "Łączenie")
