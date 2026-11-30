import os
from pathlib import Path

import pytest

os.environ.setdefault("CONVERTER_API_KEY", "test-key")

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from converter import ConversionError, convert_to_pdf, find_soffice  # noqa: E402

KEY = {"X-Api-Key": main.settings.api_key}


@pytest.fixture
def callbacks(monkeypatch):
    sent = []

    async def fake_callback(job_id, callback_url, pdf, error):
        sent.append({"job_id": job_id, "url": callback_url, "pdf": pdf.read_bytes() if pdf else None, "error": error})

    monkeypatch.setattr(main, "_send_callback", fake_callback)
    monkeypatch.setattr(main, "find_soffice", lambda configured="": "soffice")
    return sent


def post(client, name="plik.xlsx", headers=KEY):
    return client.post(
        "/convert",
        headers=headers,
        data={"job_id": "abc", "callback_url": "http://django/callback/"},
        files={"file": (name, b"fake xlsx", "application/octet-stream")},
    )


def test_requires_api_key(callbacks):
    with TestClient(main.app) as client:
        assert post(client, headers={"X-Api-Key": "zly"}).status_code == 401
    assert callbacks == []


def test_rejects_unsupported_file(callbacks):
    with TestClient(main.app) as client:
        assert post(client, name="obraz.png").status_code == 400


def test_success_sends_pdf_to_callback(callbacks, monkeypatch):
    def fake_convert(source, out_dir, soffice, timeout):
        pdf = out_dir / "source.pdf"
        pdf.write_bytes(b"%PDF-1.4 ok")
        return pdf

    monkeypatch.setattr(main, "convert_to_pdf", fake_convert)
    with TestClient(main.app) as client:
        response = post(client)
    assert response.status_code == 202
    assert callbacks == [{"job_id": "abc", "url": "http://django/callback/", "pdf": b"%PDF-1.4 ok", "error": ""}]


def test_failure_is_reported_to_callback(callbacks, monkeypatch):
    def failing_convert(*args):
        raise ConversionError("Przekroczono limit czasu konwersji (1 s).")

    monkeypatch.setattr(main, "convert_to_pdf", failing_convert)
    with TestClient(main.app) as client:
        assert post(client).status_code == 202
    assert callbacks[0]["pdf"] is None
    assert "limit czasu" in callbacks[0]["error"]


def test_missing_libreoffice_is_reported(callbacks, monkeypatch):
    monkeypatch.setattr(main, "find_soffice", lambda configured="": None)
    with TestClient(main.app) as client:
        assert post(client).status_code == 202
    assert "LibreOffice" in callbacks[0]["error"]


@pytest.mark.skipif(not find_soffice(), reason="LibreOffice nie jest zainstalowany")
def test_real_libreoffice_conversion(tmp_path):
    source = tmp_path / "arkusz.csv"
    source.write_text("Krok;Opis\n1;Sprawdź stanowisko\n", encoding="utf-8")
    pdf = convert_to_pdf(source, tmp_path, find_soffice(), timeout=120)
    assert pdf.read_bytes().startswith(b"%PDF")


def test_missing_output_raises(tmp_path):
    # „soffice”, który nic nie tworzy – python zamiast LibreOffice
    import sys

    with pytest.raises(ConversionError):
        convert_to_pdf(Path(tmp_path / "x.xlsx"), tmp_path, sys.executable, timeout=30)


def test_rejects_non_ascii_stamp(callbacks):
    with TestClient(main.app) as client:
        response = client.post(
            "/convert", headers=KEY,
            data={"job_id": "abc", "callback_url": "http://django/callback/", "stamp_text": "Łączenie"},
            files={"file": ("plik.xlsx", b"x", "application/octet-stream")},
        )
    assert response.status_code == 400
    assert callbacks == []


def test_stamp_is_added_to_converted_pdf(callbacks, monkeypatch, tmp_path):
    from tests.test_stamp import decode_first_page, make_pdf

    def fake_convert(source, out_dir, soffice, timeout):
        pdf = out_dir / "source.pdf"
        make_pdf(pdf, pages=1)
        return pdf

    monkeypatch.setattr(main, "convert_to_pdf", fake_convert)
    with TestClient(main.app) as client:
        response = client.post(
            "/convert", headers=KEY,
            data={"job_id": "abc", "callback_url": "http://django/callback/",
                  "stamp_text": "BGSDOC|INS-0001|3|A|B|C", "stamp_label": "INS-0001 v3"},
            files={"file": ("plik.xlsx", b"x", "application/octet-stream")},
        )
    assert response.status_code == 202
    result = tmp_path / "result.pdf"
    result.write_bytes(callbacks[0]["pdf"])
    assert decode_first_page(result)[0] == "BGSDOC|INS-0001|3|A|B|C"
