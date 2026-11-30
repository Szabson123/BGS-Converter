import zipfile
from pathlib import Path

import pytest
from pypdf import PdfReader

from converter import _strip_hidden_print_areas, convert_to_pdf, find_soffice, skip_hidden_sheets

NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ' \
     'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


# Domyślnie bez <bookViews> – aktywny jest wtedy 1. arkusz, czyli ukryty (najtrudniejszy przypadek)
def workbook_xml(hidden_first: bool = True, book_views: str = "") -> str:
    state = ' state="hidden"' if hidden_first else ""
    return (
        f'<workbook {NS}>{book_views}<sheets>'
        f'<sheet name="Ukryty" sheetId="4"{state} r:id="rId1"/>'
        '<sheet name="Widoczny" sheetId="1" r:id="rId2"/>'
        '</sheets><definedNames>'
        '<definedName name="_xlnm.Print_Area" localSheetId="0">Ukryty!$A$1:$B$2</definedName>'
        '<definedName name="_xlnm.Print_Area" localSheetId="1">Widoczny!$A$1:$B$2</definedName>'
        '<definedName name="_xlnm.Print_Titles" localSheetId="0">Ukryty!$1:$1</definedName>'
        '<definedName name="Stawka">Ukryty!$B$1</definedName>'
        '</definedNames></workbook>'
    )


def make_xlsx(path: Path, hidden_first: bool = True, book_views: str = "") -> Path:
    sheet = lambda text: (  # noqa: E731
        f'<worksheet {NS}><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>{text}</t></is></c></row>'
        '</sheetData></worksheet>'
    )
    rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>'))
        archive.writestr("_rels/.rels", (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>'))
        archive.writestr("xl/_rels/workbook.xml.rels", (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{rel}/worksheet" Target="worksheets/sheet2.xml"/>'
            '</Relationships>'))
        archive.writestr("xl/workbook.xml", workbook_xml(hidden_first, book_views))
        archive.writestr("xl/worksheets/sheet1.xml", sheet("TAJNE UKRYTE"))
        archive.writestr("xl/worksheets/sheet2.xml", sheet("Instrukcja widoczna"))
    return path


def test_strips_only_hidden_sheet_print_settings():
    result = _strip_hidden_print_areas(workbook_xml())
    assert "Ukryty!$A$1:$B$2" not in result
    assert "Ukryty!$1:$1" not in result
    assert "Widoczny!$A$1:$B$2" in result  # widoczny arkusz drukuje się jak dotąd
    assert '<definedName name="Stawka">Ukryty!$B$1</definedName>' in result  # zwykłe nazwy zostają
    assert 'state="hidden"' in result  # arkusz zostaje w pliku – formuły dalej działają


@pytest.mark.parametrize("book_views, expected", [
    ("", '<bookViews><workbookView activeTab="1"/></bookViews><sheets>'),
    ('<bookViews><workbookView xWindow="0"/></bookViews>', '<workbookView activeTab="1" xWindow="0"/>'),
    ('<bookViews><workbookView activeTab="0"/></bookViews>', '<workbookView activeTab="1"/>'),
])
def test_active_tab_moves_off_hidden_sheet(book_views, expected):
    assert expected in _strip_hidden_print_areas(workbook_xml(book_views=book_views))


def test_workbook_without_hidden_sheets_is_untouched(tmp_path):
    source = make_xlsx(tmp_path / "jawny.xlsx", hidden_first=False)
    assert skip_hidden_sheets(source, tmp_path) == source


def test_non_zip_and_other_formats_pass_through(tmp_path):
    fake = tmp_path / "zepsuty.xlsx"
    fake.write_bytes(b"to nie jest zip")
    assert skip_hidden_sheets(fake, tmp_path) == fake
    ods = tmp_path / "arkusz.ods"
    ods.write_bytes(b"x")
    assert skip_hidden_sheets(ods, tmp_path) == ods


@pytest.mark.skipif(not find_soffice(), reason="LibreOffice nie jest zainstalowany")
@pytest.mark.parametrize("book_views", ["", '<bookViews><workbookView activeTab="1"/></bookViews>'])
def test_hidden_sheet_is_not_in_pdf(tmp_path, book_views):
    source = make_xlsx(tmp_path / "instrukcja.xlsx", book_views=book_views)
    work = tmp_path / "work"
    work.mkdir()

    pdf = convert_to_pdf(skip_hidden_sheets(source, work), work, find_soffice(), timeout=120)

    text = " ".join(page.extract_text() or "" for page in PdfReader(str(pdf)).pages)
    assert "Instrukcja widoczna" in text
    assert "TAJNE" not in text
