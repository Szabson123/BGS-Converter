"""
BGS Converter – mikroserwis konwersji arkuszy (xlsx/xls/xlsm/ods) do PDF.

Przepływ (fire & forget):
1. Django wysyła POST /convert (plik + job_id + callback_url) → od razu 202.
2. Konwersja w tle (LibreOffice), najwyżej CONVERTER_MAX_PARALLEL naraz.
3. Wynik wraca POST-em na callback_url: status=done + plik PDF albo status=failed + error.
"""
import asyncio
import hmac
import logging
import shutil
import tempfile
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, status
from starlette.concurrency import run_in_threadpool

from config import settings
from converter import SUPPORTED_EXTENSIONS, ConversionError, convert_to_pdf, find_soffice

logger = logging.getLogger("bgs.converter")

app = FastAPI(title="BGS Converter")
_slots = asyncio.Semaphore(settings.max_parallel)


def require_api_key(x_api_key: str = Header(default="")) -> None:
    if not hmac.compare_digest(x_api_key, settings.api_key):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Nieprawidłowy klucz API.")


@app.get("/health")
def health():
    soffice = find_soffice(settings.soffice_path)
    return {"status": "ok" if soffice else "no-libreoffice", "soffice": soffice}


@app.post("/convert", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_api_key)])
async def convert(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    job_id: str = Form(...),
    callback_url: str = Form(...),
):
    extension = Path(file.filename or "").suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Nieobsługiwany typ pliku: {extension or 'brak rozszerzenia'}.")
    if not callback_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="callback_url musi być adresem http(s).")

    work_dir = Path(tempfile.mkdtemp(prefix="bgs-convert-"))
    # Nazwa źródła stała – oryginalna nazwa nie trafia do linii poleceń, a PDF ma przewidywalną nazwę
    source = work_dir / f"source{extension}"
    try:
        size = await run_in_threadpool(_save_upload, file, source, settings.max_upload_mb * 1024 * 1024)
    except ValueError as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    logger.info("Job %s accepted (%s, %d B)", job_id, file.filename, size)
    background_tasks.add_task(_process_job, job_id, callback_url, work_dir, source)
    return {"job_id": job_id, "status": "accepted"}


def _save_upload(upload: UploadFile, target: Path, limit: int) -> int:
    written = 0
    with target.open("wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                raise ValueError(f"Plik przekracza limit {limit // (1024 * 1024)} MB.")
            out.write(chunk)
    return written


async def _process_job(job_id: str, callback_url: str, work_dir: Path, source: Path) -> None:
    try:
        pdf: Path | None = None
        error = ""
        async with _slots:
            soffice = find_soffice(settings.soffice_path)
            if not soffice:
                error = "Na serwerze konwertera nie znaleziono LibreOffice (soffice)."
            else:
                try:
                    pdf = await run_in_threadpool(convert_to_pdf, source, work_dir, soffice, settings.timeout_seconds)
                except ConversionError as exc:
                    error = str(exc)
                except Exception as exc:  # noqa: BLE001 – każdy błąd ma wrócić do Django jako „failed”
                    logger.exception("Job %s crashed", job_id)
                    error = f"Nieoczekiwany błąd konwertera: {exc}"
        await _send_callback(job_id, callback_url, pdf, error)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


async def _send_callback(job_id: str, callback_url: str, pdf: Path | None, error: str) -> None:
    data = {"job_id": job_id, "status": "done" if pdf else "failed", "error": error}
    headers = {"X-Api-Key": settings.api_key}
    for attempt in range(1, settings.callback_retries + 1):
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                if pdf:
                    with pdf.open("rb") as handle:
                        response = await client.post(
                            callback_url, data=data, headers=headers,
                            files={"pdf": ("document.pdf", handle, "application/pdf")},
                        )
                else:
                    response = await client.post(callback_url, data=data, headers=headers)
            # 4xx = Django świadomie odrzucił (np. nieaktualne zlecenie) – ponawianie nic nie da
            if response.status_code < 500:
                logger.info("Job %s callback → %s (%s)", job_id, response.status_code, data["status"])
                return
            logger.warning("Job %s callback attempt %d → %s", job_id, attempt, response.status_code)
        except httpx.HTTPError as exc:
            logger.warning("Job %s callback attempt %d failed: %s", job_id, attempt, exc)
        if attempt < settings.callback_retries:
            await asyncio.sleep(2 ** attempt)
    logger.error("Job %s: callback not delivered after %d attempts", job_id, settings.callback_retries)
