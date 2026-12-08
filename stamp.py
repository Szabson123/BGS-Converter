import io
import os
from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas
from ppf.datamatrix import DataMatrix

MAX_STAMP_LENGTH = 300
CODE_SIZE = 10 * mm      # bok samego kodu (najwyżej)
MIN_CODE_SIZE = 7 * mm   # mniejszy nie wciskamy w lukę – wtedy kod idzie do rogu strony
MARGIN = 6 * mm          # odstęp od prawej krawędzi strony (pozycja zapasowa)
TOP_MARGIN = 3 * mm      # odstęp od górnej krawędzi strony (pozycja zapasowa)
BORDER_ROOM = 4          # pt nad najwyższym tekstem na linię tabeli wokół niego
GAP = 1.5 * mm           # odstęp kodu od napisu "Formularz" i od tytułu
QUIET_ZONE_MODULES = 1   # biała ramka wokół kodu (w modułach) – bez niej skanery gubią krawędź
LABEL_HEIGHT = 2.6 * mm
# Kod stawiamy na lewo od prawego bloku nagłówka (między tytułem a tym blokiem) – kotwicą jest najwyżej położone
# pole bloku: "Formularz:" (P010a), "Form" (F043), "Strona :" / "Modyfikacja :" (spis zmian)
ANCHOR_WORDS = {'formularz', 'form', 'strona', 'modyfikacja', 'mod'}
ANCHOR_AREA = 0.25       # kotwicy szukamy tylko w górnej części strony (ułamek wysokości)
WIDE_CHAR = 0.7          # szerokość znaku spoza Latin-1 (np. cyrylica) względem rozmiaru czcionki


class StampError(Exception):
    pass


@dataclass
class Placement:
    left: float   # lewa krawędź kodu
    top: float    # górna krawędź kodu
    size: float   # bok kodu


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
    # Obrót strony przenosimy do treści – wtedy „góra” i „prawo” to po prostu góra i prawo mediabox
    if page.rotation:
        page.transfer_rotation_to_content()

    box = page.mediabox
    left, bottom = float(box.left), float(box.bottom)
    right, top = left + float(box.width), bottom + float(box.height)

    label_height = LABEL_HEIGHT if label else 0
    items = _text_items(page)
    placement = _next_to_anchor(page, items, label_height) or _top_corner(items, right, top, label_height)

    overlay = io.BytesIO()
    pdf = canvas.Canvas(overlay, pagesize=(right, top))
    _draw(pdf, matrix, placement, label)
    pdf.save()
    overlay.seek(0)

    page.merge_page(PdfReader(overlay).pages[0])

    tmp_path = pdf_path.with_suffix(".stamped.pdf")
    with tmp_path.open("wb") as handle:
        writer.write(handle)
    os.replace(tmp_path, pdf_path)


def _text_items(page) -> list[tuple[float, float, float, str]]:
    """
    Poziome fragmenty tekstu strony: (x, y linii bazowej, rozmiar czcionki, tekst) we współrzędnych strony.
    Tekst obrócony pomijamy – nagłówek instrukcji jest poziomy, a obrócony układ to i tak pozycja zapasowa.
    """
    items = []

    def visit(text, cm, tm, font_dict, font_size):
        text = text.strip()
        if not text:
            return
        a, b, c, d, e, f = cm
        # Macierz tekstu w przestrzeni strony (tm × cm)
        ma, mb = tm[0] * a + tm[1] * c, tm[0] * b + tm[1] * d
        mc, md = tm[2] * a + tm[3] * c, tm[2] * b + tm[3] * d
        if ma <= 0 or abs(mb) > 0.01 * ma or abs(mc) > 0.01 * abs(md or 1):
            return
        x = tm[4] * a + tm[5] * c + e
        y = tm[4] * b + tm[5] * d + f
        items.append((x, y, font_size * abs(ma * md - mb * mc) ** 0.5, text))

    try:
        page.extract_text(visitor_text=visit)
    except Exception:  # noqa: BLE001 – nietypowy PDF: wtedy po prostu pozycja zapasowa
        return []
    return items


def _text_width(text: str, font_size: float) -> float:
    """Szacowana szerokość tekstu – metryki Helvetica-Bold (pogrubiona = bezpieczny zapas dla tytułów)."""
    latin = ''.join(ch for ch in text if ord(ch) < 256)
    other = len(text) - len(latin)
    return stringWidth(latin, 'Helvetica-Bold', font_size) + other * WIDE_CHAR * font_size


def _anchor_word(text: str) -> str:
    words = text.replace(':', ' ').split()
    return words[0].lower() if words else ''


def _top_corner(items, right: float, top: float, label_height: float) -> Placement:
    """Prawy górny róg, w pasie nad najwyższym tekstem strony (kod mniejszy, gdy pas jest wąski)."""
    highest = max((y + 0.9 * font_size for _, y, font_size, _ in items), default=top - CODE_SIZE * 2) + BORDER_ROOM
    room = top - TOP_MARGIN - highest - label_height
    size = max(MIN_CODE_SIZE, min(CODE_SIZE, room))
    return Placement(left=right - MARGIN - size, top=top - TOP_MARGIN, size=size)


def _next_to_anchor(page, items, label_height: float) -> Placement | None:
    """
    Miejsce na kod tuż na lewo od kotwicy (najwyżej położonego pola prawego bloku nagłówka), górą równo z nią.
    Rozmiar dopasowany do luki między końcem tytułu a kotwicą; za ciasno albo brak kotwicy -> None.
    """
    box = page.mediabox
    area_bottom = float(box.top) - ANCHOR_AREA * float(box.height)
    # Prawy blok nagłówka – kotwica w górnej części i w prawej połowie strony
    middle = float(box.left) + float(box.width) / 2
    anchors = [item for item in items
               if item[1] > area_bottom and item[0] > middle and _anchor_word(item[3]) in ANCHOR_WORDS]
    if not anchors:
        return None
    # Najwyżej położona; przy tej samej wysokości (±2 pt) – ta bardziej na lewo
    top_y = max(item[1] for item in anchors)
    anchor_x, anchor_y, anchor_size, _ = min((item for item in anchors if item[1] >= top_y - 2), key=lambda i: i[0])

    code_right = anchor_x - GAP
    code_top = anchor_y + 0.7 * anchor_size  # równo z górą wielkich liter napisu (pod górną linią tabeli)

    def blocking_end(size: float) -> float:
        """Prawy koniec tekstu na lewo od napisu w pasie, który zająłby kod."""
        band_bottom = code_top - size - label_height
        ends = [
            x + _text_width(text, font_size)
            for x, y, font_size, text in items
            if x < anchor_x - 1 and band_bottom - font_size < y < code_top
        ]
        return max(ends, default=0.0)

    size = CODE_SIZE
    while size >= MIN_CODE_SIZE:
        if code_right - size - GAP >= blocking_end(size):
            if code_right - size >= float(box.left) + MARGIN:
                return Placement(left=code_right - size, top=code_top, size=size)
            return None
        size -= 0.5 * mm
    return None


def _draw(pdf: canvas.Canvas, matrix: list[list[int]], placement: Placement, label: str) -> None:
    rows, cols = len(matrix), len(matrix[0])
    module = placement.size / max(rows, cols)
    quiet = QUIET_ZONE_MODULES * module
    label_height = LABEL_HEIGHT if label else 0

    code_left = placement.left
    code_top = placement.top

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
        pdf.setFont("Helvetica", 5)
        pdf.drawCentredString(code_left + cols * module / 2, code_top - rows * module - quiet - 1.9 * mm, label)
