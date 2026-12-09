"""
BGS Converter – mikroserwis konwersji arkuszy (xlsx/xls/xlsm/ods) do PDF.

Przepływ (fire & forget):
1. Django wysyła POST /convert (plik + job_id + callback_url) → od razu 202.
2. Konwersja w tle (LibreOffice), najwyżej CONVERTER_MAX_PARALLEL naraz.
3. Opcjonalnie na 1. stronie dorysowany jest kod DataMatrix (stamp_text) z podpisem (stamp_label).
4. Wynik wraca POST-em na callback_url: status=done + plik PDF albo status=failed + error.

POST /footer (synchronicznie): gotowy PDF + title + entries (JSON) → ten sam PDF z tabelką zatwierdzeń na każdej stronie.
Django woła to po zatwierdzeniu wersji przez wszystkie sekcje (bez LibreOffice – trwa ułamek sekundy).
"""
import asyncio
import hmac
import json
import logging
import shutil
import tempfile
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile, status
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from config import settings
from converter import SUPPORTED_EXTENSIONS, ConversionError, convert_to_pdf, find_soffice, skip_hidden_sheets
from footer import Entry, add_approval_footer, validate_footer
from stamp import StampError, stamp_datamatrix, validate_stamp_text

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
    # Opcjonalnie: treść kodu DataMatrix w prawym górnym rogu 1. strony i podpis pod nim (ASCII)
    stamp_text: str = Form(""),
    stamp_label: str = Form(""),
):
    extension = Path(file.filename or "").suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"Nieobsługiwany typ pliku: {extension or 'brak rozszerzenia'}.")
    if not callback_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="callback_url musi być adresem http(s).")
    try:
        if stamp_text:
            validate_stamp_text(stamp_text)
        if stamp_label:
            validate_stamp_text(stamp_label)
    except StampError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    work_dir = Path(tempfile.mkdtemp(prefix="bgs-convert-"))
    # Nazwa źródła stała – oryginalna nazwa nie trafia do linii poleceń, a PDF ma przewidywalną nazwę
    source = work_dir / f"source{extension}"
    try:
        size = await run_in_threadpool(_save_upload, file, source, settings.max_upload_mb * 1024 * 1024)
    except ValueError as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    logger.info("Job %s accepted (%s, %d B)", job_id, file.filename, size)
    background_tasks.add_task(_process_job, job_id, callback_url, work_dir, source, stamp_text, stamp_label)
    return {"job_id": job_id, "status": "accepted"}


@app.post("/footer", dependencies=[Depends(require_api_key)])
async def footer(file: UploadFile = File(...), title: str = Form(""), entries: str = Form(...)):
    """entries: JSON – lista {"label": "Engineering", "name": "Anna Nowak", "date": "09.12.2026"}."""
    try:
        items = json.loads(entries)
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ValueError
        parsed = [Entry(str(item.get("label", "")), str(item.get("name", "")), str(item.get("date", "")))
                  for item in items]
        validate_footer(title, parsed)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="entries musi być listą JSON obiektów {label, name, date}.") from exc
    except StampError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    work_dir = Path(tempfile.mkdtemp(prefix="bgs-footer-"))
    try:
        pdf = work_dir / "document.pdf"
        try:
            await run_in_threadpool(_save_upload, file, pdf, settings.max_upload_mb * 1024 * 1024)
        except ValueError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        if not pdf.read_bytes()[:5] == b"%PDF-":
            raise HTTPException(status_code=400, detail="Przesłany plik nie jest PDF.")
        try:
            await run_in_threadpool(add_approval_footer, pdf, title, parsed, settings.footer_font)
        except StampError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(content=pdf.read_bytes(), media_type="application/pdf")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def _save_upload(upload: UploadFile, target: Path, limit: int) -> int:
    written = 0
    with target.open("wb") as out:
        while chunk := upload.file.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                raise ValueError(f"Plik przekracza limit {limit // (1024 * 1024)} MB.")
            out.write(chunk)
    return written


async def _process_job(
    job_id: str, callback_url: str, work_dir: Path, source: Path, stamp_text: str = "", stamp_label: str = "",
) -> None:
    try:
        pdf: Path | None = None
        error = ""
        async with _slots:
            soffice = find_soffice(settings.soffice_path)
            if not soffice:
                error = "Na serwerze konwertera nie znaleziono LibreOffice (soffice)."
            else:
                try:
                    printable = await run_in_threadpool(skip_hidden_sheets, source, work_dir)
                    pdf = await run_in_threadpool(convert_to_pdf, printable, work_dir, soffice, settings.timeout_seconds)
                    if stamp_text:
                        await run_in_threadpool(stamp_datamatrix, pdf, stamp_text, stamp_label)
                except (ConversionError, StampError) as exc:
                    pdf = None  # PDF bez zamówionego kodu nie może trafić do Django jako gotowy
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
