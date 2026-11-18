"""Konwersja arkuszy do PDF przez LibreOffice (headless) – ten sam kod na Windows i Linux."""
import os
import shutil
import subprocess
import tempfile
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
