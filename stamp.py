
import io
import os
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from ppf.datamatrix import DataMatrix

MAX_STAMP_LENGTH = 300
CODE_SIZE = 15 * mm      # bok samego kodu
MARGIN = 6 * mm          # odstęp od krawędzi strony
QUIET_ZONE_MODULES = 1   # biała ramka wokół kodu (w modułach) – bez niej skanery gubią krawędź


class StampError(Exception):
    pass


def validate_stamp_text(text: str) -> None:
    if len(text) > MAX_STAMP_LENGTH:
        raise StampError(f"Treść kodu jest za długa (maks. {MAX_STAMP_LENGTH} znaków).")
    if not text.isascii() or not text.isprintable():
        raise StampError("Treść kodu musi być tekstem ASCII bez znaków sterujących.")


def stamp_datamatrix(pdf_path: Path, text: str, label: str = "") -> None:
    """Dorysowuje kod (i opcjonalny podpis pod nim) na pierwszej stronie – plik jest nadpisywany."""
    validate_stamp_text(text)
    try:
        matrix = DataMatrix(text).matrix
    except Exception as exc:  # noqa: BLE001 – biblioteka rzuca różne wyjątki dla niekodowalnej treści
        raise StampError(f"Nie udało się zakodować DataMatrix: {exc}") from exc

    writer = PdfWriter(clone_from=PdfReader(str(pdf_path)))
    if not writer.pages:
        raise StampError("PDF nie ma stron.")
    page = writer.pages[0]
    # Obrót strony przenosimy do treści – wtedy „prawy górny róg” to po prostu prawy górny róg mediabox
    if page.rotation:
        page.transfer_rotation_to_content()

    box = page.mediabox
    left, bottom = float(box.left), float(box.bottom)
    width, height = float(box.width), float(box.height)

    overlay = io.BytesIO()
    pdf = canvas.Canvas(overlay, pagesize=(left + width, bottom + height))
    _draw(pdf, matrix, left + width, bottom + height, label)
    pdf.save()
    overlay.seek(0)

    page.merge_page(PdfReader(overlay).pages[0])

    tmp_path = pdf_path.with_suffix(".stamped.pdf")
    with tmp_path.open("wb") as handle:
        writer.write(handle)
    os.replace(tmp_path, pdf_path)


def _draw(pdf: canvas.Canvas, matrix: list[list[int]], right: float, top: float, label: str) -> None:
    rows, cols = len(matrix), len(matrix[0])
    module = CODE_SIZE / max(rows, cols)
    quiet = QUIET_ZONE_MODULES * module
    label_height = 2.6 * mm if label else 0

    code_left = right - MARGIN - cols * module
    code_top = top - MARGIN

    # Białe tło pod kodem i podpisem – czytelne także na zadrukowanym nagłówku arkusza
    pdf.setFillColorRGB(1, 1, 1)
    pdf.rect(code_left - quiet, code_top - rows * module - quiet - label_height,
             cols * module + 2 * quiet, rows * module + 2 * quiet + label_height, stroke=0, fill=1)

    pdf.setFillColorRGB(0, 0, 0)
    for r, row in enumerate(matrix):
        for c, dark in enumerate(row):
            if dark:
                # Lekka zakładka (0.02 mm) – bez szczelin między modułami w niektórych przeglądarkach PDF
                pdf.rect(code_left + c * module, code_top - (r + 1) * module,
                         module + 0.02 * mm, module + 0.02 * mm, stroke=0, fill=1)

    if label:
        pdf.setFont("Helvetica", 5.5)
        pdf.drawCentredString(code_left + cols * module / 2, code_top - rows * module - quiet - 1.9 * mm, label)
