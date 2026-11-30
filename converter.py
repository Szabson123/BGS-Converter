"""Konwersja arkuszy do PDF przez LibreOffice (headless) – ten sam kod na Windows i Linux."""
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

SUPPORTED_EXTENSIONS = {".xlsx", ".xlsm", ".xls", ".ods"}

_WINDOWS_CANDIDATES = [
    Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "LibreOffice" / "program" / "soffice.exe",
    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "LibreOffice" / "program" / "soffice.exe",
]


class ConversionError(Exception):
    pass


def find_soffice(configured: str = "") -> str | None:
    """Ścieżka do soffice: z konfiguracji, z PATH (Linux), albo z domyślnej instalacji na Windows."""
    if configured:
        return configured if Path(configured).exists() else None
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in _WINDOWS_CANDIDATES:
        if candidate.exists():
            return str(candidate)
    return None


_OOXML_EXTENSIONS = {".xlsx", ".xlsm"}
_SHEET_RE = re.compile(r"<(?:\w+:)?sheet\b[^>]*>")
_HIDDEN_RE = re.compile(r'\bstate="(?:hidden|veryHidden)"')
_ACTIVE_TAB_RE = re.compile(r'(\bactiveTab=)"(\d+)"')
_WORKBOOK_VIEW_RE = re.compile(r"<(?:\w+:)?workbookView\b")
_SHEETS_RE = re.compile(r"<((?:\w+:)?)sheets>")
_PRINT_NAME_RE = re.compile(
    r'<((?:\w+:)?definedName)\b(?=[^>]*\bname="_xlnm\.Print_(?:Area|Titles)")[^>]*\blocalSheetId="(\d+)"[^>]*>'
    r".*?</\1>",
    re.DOTALL,
)


def _strip_hidden_print_areas(workbook_xml: str) -> str:
    """
    LibreOffice drukuje ukryty arkusz tylko, gdy ma obszar wydruku albo jest aktywną zakładką –
    usuwamy więc obszary wydruku ukrytych arkuszy i przenosimy aktywną zakładkę na pierwszy widoczny.
    """
    sheets_part = workbook_xml.split("<definedNames", 1)[0]
    tags = _SHEET_RE.findall(sheets_part)
    hidden = {str(i) for i, tag in enumerate(tags) if _HIDDEN_RE.search(tag)}
    visible = [str(i) for i in range(len(tags)) if str(i) not in hidden]
    if not hidden or not visible:
        return workbook_xml

    workbook_xml = _PRINT_NAME_RE.sub(lambda m: "" if m.group(2) in hidden else m.group(0), workbook_xml)
    if _ACTIVE_TAB_RE.search(workbook_xml):
        return _ACTIVE_TAB_RE.sub(
            lambda m: f'{m.group(1)}"{visible[0]}"' if m.group(2) in hidden else m.group(0), workbook_xml)
    if "0" not in hidden:
        return workbook_xml  # brak activeTab = pierwszy arkusz, a ten jest widoczny
    active = f'activeTab="{visible[0]}"'
    if _WORKBOOK_VIEW_RE.search(workbook_xml):
        return _WORKBOOK_VIEW_RE.sub(rf"\g<0> {active}", workbook_xml, count=1)
    # Bez <bookViews> – dopisujemy go przed <sheets> (z tym samym prefiksem przestrzeni nazw)
    return _SHEETS_RE.sub(
        lambda m: f"<{m[1]}bookViews><{m[1]}workbookView {active}/></{m[1]}bookViews>{m[0]}",
        workbook_xml, count=1)


def skip_hidden_sheets(source: Path, work_dir: Path) -> Path:
    """
    Kopia arkusza, w której ukryte arkusze nie trafią do PDF. LibreOffice pomija ukryte arkusze,
    chyba że mają ustawiony obszar wydruku – więc tylko ten obszar usuwamy. Arkusze zostają w pliku,
    więc formuły odwołujące się do nich działają bez zmian. Dotyczy .xlsx/.xlsm; inne formaty bez zmian.
    """
    if source.suffix.lower() not in _OOXML_EXTENSIONS:
        return source
    try:
        with zipfile.ZipFile(source) as archive:
            original = archive.read("xl/workbook.xml").decode("utf-8")
            changed = _strip_hidden_print_areas(original)
            if changed == original:
                return source
            target = work_dir / f"{source.stem}.visible{source.suffix}"
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
                for item in archive.infolist():
                    data = changed.encode("utf-8") if item.filename == "xl/workbook.xml" else archive.read(item)
                    out.writestr(item, data)
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError):
        return source  # nietypowy plik – niech LibreOffice spróbuje z oryginałem
    return target


def convert_to_pdf(source: Path, out_dir: Path, soffice: str, timeout: int) -> Path:
    """
    Konwertuje plik do PDF w out_dir. Każde wywołanie ma własny, tymczasowy profil LibreOffice –
    bez tego równoległe konwersje blokują się nawzajem na wspólnym profilu.
    """
    with tempfile.TemporaryDirectory(prefix="lo-profile-") as profile_dir:
        command = [
            soffice,
            f"-env:UserInstallation={Path(profile_dir).as_uri()}",
            "--headless", "--norestore", "--nologo", "--nolockcheck", "--nodefault",
            "--convert-to", "pdf",
            "--outdir", str(out_dir),
            str(source),
        ]
        try:
            result = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise ConversionError(f"Przekroczono limit czasu konwersji ({timeout} s).") from exc
        except OSError as exc:
            raise ConversionError(f"Nie udało się uruchomić LibreOffice: {exc}") from exc

    pdf = out_dir / f"{source.stem}.pdf"
    if not pdf.exists() or pdf.stat().st_size == 0:
        details = (result.stderr or result.stdout or b"").decode("utf-8", errors="replace").strip()
        raise ConversionError(f"LibreOffice nie utworzył PDF (kod {result.returncode}). {details[-500:]}".strip())
    return pdf
