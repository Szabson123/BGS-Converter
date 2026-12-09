"""
Stopka z zatwierdzeniami (BGS::DOC) dorysowywana na dole każdej strony gotowego PDF – mała tabelka:

  ┌────────────────────┬──────────────────────────┬──────────────────────────┬─────────
  │ ZATWIERDZONO W BGS │ OPRACOWANIE   09.12.2026 │ ENGINEERING   10.12.2026 │ ...
  │ INS-0010 v2        │ Jan Kowalski             │ Anna Nowak               │
  └────────────────────┴──────────────────────────┴──────────────────────────┴─────────

Dane przychodzą z Django: title (np. "INS-0010 v2") i entries – lista {label, name, date}.
Szerokość tabelki = szerokość strony bez marginesów (jak tabele arkusza); pola wpisów są równe,
za długie nazwisko dostaje mniejszą czcionkę, a w ostateczności jest skracane.

Miejsce: najniższy pusty pas (bez tekstu, linii i grafiki) w dolnej części strony – szukany na wyrenderowanej stronie,
bo arkusze mają własną stopkę przy samej krawędzi i tabele dociągnięte do dołu. Tabelka trafia więc zwykle tuż nad
stopkę z Excela. Gdy pustego pasa nie ma, idzie na sam dół (na białym tle).
"""
import io
import os
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from stamp import StampError

MAX_ENTRIES = 8
MAX_FIELD_LENGTH = 120
TITLE_CAPTION = "ZATWIERDZONO W BGS"

SIDE_MARGIN = 8 * mm
BOTTOM_MARGIN = 4 * mm     # najniżej – bliżej krawędzi drukarki często nie drukują
CLEARANCE = 1 * mm         # pusty margines nad i pod tabelką w znalezionym pasie
SEARCH_AREA = 0.15         # pustego pasa szukamy w dolnej części strony (ułamek wysokości)
RENDER_SCALE = 2           # piksele na punkt przy szukaniu pustego pasa
INK_LEVEL = 235            # jaśniejsze piksele (0–255) traktujemy jak puste tło

ROW_HEIGHT = 8.5 * mm
CELL_PAD = 1.6 * mm
CAPTION_SIZE = 5           # etykieta (sekcja) i data – małe, szare
NAME_SIZE = 7.5            # nazwisko – pogrubione
MIN_NAME_SIZE = 5.5
CAPTION_GRAY = 0.42
BORDER_GRAY = 0.35
TITLE_FILL = 0.92          # tło pola z numerem dokumentu

# Czcionki z polskimi znakami: FOOTER_FONT z .env (zwykła; pogrubiona obok jako *-Bold.ttf) albo pierwsze znalezione
_FONT_CANDIDATES = [
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/TTF/DejaVuSans.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ("/usr/share/fonts/liberation-sans/LiberationSans-Regular.ttf",
     "/usr/share/fonts/liberation-sans/LiberationSans-Bold.ttf"),
    ("C:/Windows/Fonts/DejaVuSans.ttf", "C:/Windows/Fonts/DejaVuSans-Bold.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
]
FALLBACK_FONTS = ("Helvetica", "Helvetica-Bold")  # bez polskich znaków – wtedy tekst jest zamieniany na ASCII


@dataclass
class Entry:
    label: str  # np. "Opracowanie", "Engineering"
    name: str   # imię i nazwisko
    date: str   # np. "09.12.2026"


def validate_footer(title: str, entries: list[Entry]) -> None:
    if not entries:
        raise StampError("Stopka nie ma żadnych wpisów.")
    if len(entries) > MAX_ENTRIES:
        raise StampError(f"Stopka może mieć najwyżej {MAX_ENTRIES} wpisów.")
    for value in [title] + [field for entry in entries for field in (entry.label, entry.name, entry.date)]:
        if len(value) > MAX_FIELD_LENGTH:
            raise StampError(f"Pole stopki jest za długie (maks. {MAX_FIELD_LENGTH} znaków).")
        if not value.isprintable():
            raise StampError("Pola stopki nie mogą zawierać znaków sterujących.")
    if not all(entry.label.strip() and entry.name.strip() for entry in entries):
        raise StampError("Każdy wpis stopki musi mieć etykietę i nazwisko.")


def _bold_next_to(regular: str) -> str:
    stem, ext = os.path.splitext(regular)
    return f"{stem.removesuffix('-Regular')}-Bold{ext}"


@lru_cache(maxsize=None)
def footer_fonts(configured: str = "") -> tuple[str, str]:
    """(zwykła, pogrubiona) – zarejestrowane TTF z polskimi znakami albo Helvetica, gdy żadnych nie ma."""
    candidates = ([(configured, _bold_next_to(configured))] if configured else []) + _FONT_CANDIDATES
    for regular, bold in candidates:
        if not os.path.isfile(regular):
            continue
        try:
            pdfmetrics.registerFont(TTFont("BGSFooter", regular))
            pdfmetrics.registerFont(TTFont("BGSFooter-Bold", bold if os.path.isfile(bold) else regular))
            return "BGSFooter", "BGSFooter-Bold"
        except Exception:  # noqa: BLE001 – uszkodzony plik czcionki: próbujemy kolejnej
            continue
    return FALLBACK_FONTS


def _ascii(text: str) -> str:
    text = text.replace("ł", "l").replace("Ł", "L")
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def _fit(text: str, font: str, size: float, width: float, min_size: float) -> tuple[str, float]:
    """Tekst i rozmiar czcionki mieszczące się w szerokości: najpierw mniejsza czcionka, potem skrócenie z „…”."""
    while size > min_size and stringWidth(text, font, size) > width:
        size -= 0.25
    if stringWidth(text, font, size) <= width:
        return text, size
    while len(text) > 1 and stringWidth(text + "…", font, size) > width:
        text = text[:-1]
    return text.rstrip() + "…", size


def _free_bottom(image, page_bottom: float, page_height: float, x0: float, x1: float,
                 needed: float) -> float | None:
    """
    Dolna krawędź tabelki w najniższym pustym pasie między BOTTOM_MARGIN a SEARCH_AREA strony
    (w poziomie: x0–x1, tam gdzie stanie tabelka). None – brak wystarczająco wysokiego pasa.
    """
    gray = image.convert("L")
    width_px, height_px = gray.size
    left_px, right_px = max(0, int(x0 * RENDER_SCALE)), min(width_px, int(x1 * RENDER_SCALE) + 1)
    lowest_row = height_px - int(BOTTOM_MARGIN * RENDER_SCALE)  # wiersz obrazu = odległość od góry
    highest_row = height_px - int(SEARCH_AREA * page_height * RENDER_SCALE)
    needed_px = int((needed + 2 * CLEARANCE) * RENDER_SCALE) + 1

    run = 0
    for row in range(lowest_row - 1, max(highest_row, 0) - 1, -1):
        darkest = gray.crop((left_px, row, right_px, row + 1)).getextrema()[0]
        run = run + 1 if darkest >= INK_LEVEL else 0
        if run >= needed_px:
            band_bottom_px = row + run  # dolny wiersz pustego pasa (pierwszy pusty od dołu)
            return page_bottom + (height_px - band_bottom_px) / RENDER_SCALE + CLEARANCE
    return None


def _draw_table(pdf: canvas.Canvas, x: float, y: float, width: float, title: str, entries: list[Entry],
                fonts: tuple[str, str]) -> None:
    """Tabelka stopki: (x, y) – lewy dolny róg."""
    regular, bold = fonts
    title_width = max(stringWidth(TITLE_CAPTION, regular, CAPTION_SIZE), stringWidth(title, bold, NAME_SIZE))
    title_width = min(title_width + 2 * CELL_PAD, width * 0.3)
    cell_width = (width - title_width) / len(entries)
    caption_y = y + ROW_HEIGHT - CELL_PAD - 0.75 * CAPTION_SIZE
    name_y = y + CELL_PAD + 0.3 * NAME_SIZE

    pdf.setFillColorRGB(1, 1, 1)
    pdf.rect(x, y, width, ROW_HEIGHT, stroke=0, fill=1)
    pdf.setFillGray(TITLE_FILL)
    pdf.rect(x, y, title_width, ROW_HEIGHT, stroke=0, fill=1)

    inner = title_width - 2 * CELL_PAD
    pdf.setFillGray(CAPTION_GRAY)
    caption, caption_size = _fit(TITLE_CAPTION, regular, CAPTION_SIZE, inner, 4)
    pdf.setFont(regular, caption_size)
    pdf.drawString(x + CELL_PAD, caption_y, caption)
    pdf.setFillGray(0)
    text, size = _fit(title, bold, NAME_SIZE, inner, MIN_NAME_SIZE)
    pdf.setFont(bold, size)
    pdf.drawString(x + CELL_PAD, name_y, text)

    for index, entry in enumerate(entries):
        left = x + title_width + index * cell_width
        inner = cell_width - 2 * CELL_PAD
        date_width = stringWidth(entry.date, regular, CAPTION_SIZE)
        pdf.setFillGray(CAPTION_GRAY)
        pdf.setFont(regular, CAPTION_SIZE)
        if entry.date:
            pdf.drawRightString(left + cell_width - CELL_PAD, caption_y, entry.date)
        label, label_size = _fit(entry.label.upper(), regular, CAPTION_SIZE,
                                 inner - date_width - (1.5 * mm if entry.date else 0), 4)
        pdf.setFont(regular, label_size)
        pdf.drawString(left + CELL_PAD, caption_y, label)
        pdf.setFillGray(0)
        name, size = _fit(entry.name, bold, NAME_SIZE, inner, MIN_NAME_SIZE)
        pdf.setFont(bold, size)
        pdf.drawString(left + CELL_PAD, name_y, name)

    pdf.setStrokeGray(BORDER_GRAY)
    pdf.setLineWidth(0.4)
    for index in range(len(entries)):
        line_x = x + title_width + index * cell_width
        pdf.line(line_x, y, line_x, y + ROW_HEIGHT)
    pdf.setLineWidth(0.6)
    pdf.rect(x, y, width, ROW_HEIGHT, stroke=1, fill=0)


def add_approval_footer(pdf_path: Path, title: str, entries: list[Entry], font_path: str = "") -> None:
    """Dorysowuje tabelkę zatwierdzeń na dole każdej strony – plik jest nadpisywany."""
    validate_footer(title, entries)
    fonts = footer_fonts(font_path)
    if fonts == FALLBACK_FONTS:
        title = _ascii(title)
        entries = [Entry(_ascii(e.label), _ascii(e.name), _ascii(e.date)) for e in entries]

    try:
        writer = PdfWriter(clone_from=PdfReader(str(pdf_path)))
        rendered = pdfium.PdfDocument(str(pdf_path))
    except Exception as exc:  # noqa: BLE001
        raise StampError(f"Nie udało się odczytać PDF: {exc}") from exc
    if not writer.pages:
        raise StampError("PDF nie ma stron.")

    try:
        for index, page in enumerate(writer.pages):
            # Obrót do treści – układ jak na wyrenderowanej stronie (pdfium też uwzględnia /Rotate)
            if page.rotation:
                page.transfer_rotation_to_content()
            box = page.mediabox
            left, bottom = float(box.left), float(box.bottom)
            width, height = float(box.width), float(box.height)
            table_width = width - 2 * SIDE_MARGIN

            image = rendered[index].render(scale=RENDER_SCALE).to_pil()
            table_bottom = _free_bottom(image, bottom, height, SIDE_MARGIN, width - SIDE_MARGIN, ROW_HEIGHT)
            if table_bottom is None:
                table_bottom = bottom + BOTTOM_MARGIN

            overlay = io.BytesIO()
            pdf = canvas.Canvas(overlay, pagesize=(left + width, bottom + height))
            _draw_table(pdf, left + SIDE_MARGIN, table_bottom, table_width, title, entries, fonts)
            pdf.save()
            overlay.seek(0)
            page.merge_page(PdfReader(overlay).pages[0])
    finally:
        rendered.close()

    tmp_path = pdf_path.with_suffix(".footer.pdf")
    with tmp_path.open("wb") as handle:
        writer.write(handle)
    os.replace(tmp_path, pdf_path)
