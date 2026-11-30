# BGS Converter

Mikroserwis FastAPI: konwersja arkuszy (`.xlsx`, `.xlsm`, `.xls`, `.ods`) do PDF przez LibreOffice (headless).
Używa go moduł BGS::DOC w Django.

## Przepływ (fire & forget)

1. Django po zapisaniu wersji z arkuszem wysyła `POST /convert` (plik, `job_id`, `callback_url`, nagłówek `X-Api-Key`).
2. Konwerter od razu odpowiada `202`, a konwertuje w tle (najwyżej `CONVERTER_MAX_PARALLEL` naraz, limit `CONVERTER_TIMEOUT`).
3. Wynik wraca `POST`-em na `callback_url`: `status=done` + plik `pdf` albo `status=failed` + `error`.
   Gdy Django nie odpowiada (5xx / brak połączenia), callback jest ponawiany (`CONVERTER_CALLBACK_RETRIES`).

Gdy Django poda `stamp_text` (ASCII), na 1. stronie PDF w prawym górnym rogu dorysowywany jest wektorowy kod
DataMatrix (~15 mm) z podpisem `stamp_label`. Django wysyła np. `BGSDOC|INS-0006|2|Rodzina|Operacja|Faza` –
po zeskanowaniu strona `/sprawdz` w BGS mówi, czy wydruk jest aktualny. Biblioteki: ppf-datamatrix (MIT),
pypdf (BSD), reportlab (BSD) – czysty Python, bez natywnych zależności.

Ukryte arkusze nie trafiają do PDF. LibreOffice drukuje ukryty arkusz tylko wtedy, gdy ma on obszar wydruku
albo jest aktywną zakładką. Dlatego przed konwersją (`.xlsx`/`.xlsm`) w kopii pliku usuwamy obszary wydruku
ukrytych arkuszy i przenosimy aktywną zakładkę na widoczny arkusz. Same arkusze zostają w pliku, więc formuły,
które się do nich odwołują, liczą się jak w Excelu.

Django oznacza wersję jako „w toku”, a po callbacku jako „PDF gotowy” albo „Błąd konwersji”.
Po błędzie (albo gdy zlecenie wisi dłużej niż `DOC_CONVERTER_STALE_MINUTES`) konwersję można ponowić z karty dokumentu.

## Konfiguracja (`.env`, wzór w `.env.example`)

| Zmienna | Opis |
|---|---|
| `CONVERTER_API_KEY` | wspólny klucz – ten sam co `DOC_CONVERTER_API_KEY` w Django |
| `SOFFICE_PATH` | ścieżka do `soffice`; puste = szukaj w `PATH`, potem w `C:\Program Files\LibreOffice` |
| `CONVERTER_MAX_PARALLEL` | ile konwersji naraz (domyślnie 2) |
| `CONVERTER_TIMEOUT` | limit jednej konwersji w sekundach (domyślnie 180) |

W Django (`BGS-backend/.env`): `DOC_CONVERTER_URL`, `DOC_CONVERTER_API_KEY`, `DOC_CONVERTER_CALLBACK_BASE`
(adres Django widziany z konwertera).

## Development (Windows)

```powershell
winget install TheDocumentFoundation.LibreOffice
python -m venv venv; .\venv\Scripts\pip install -r requirements.txt
.\venv\Scripts\python -m uvicorn main:app --port 8002
```

`GET /health` pokazuje, czy LibreOffice został znaleziony.

## Produkcja (Linux)

```bash
sudo apt install libreoffice-calc-nogui fonts-crosextra-carlito fonts-crosextra-caladea fonts-liberation fonts-dejavu
python3 -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/uvicorn main:app --host 127.0.0.1 --port 8002
```

Czcionki są ważne: Carlito/Caladea mają wymiary Calibri/Cambria, Liberation – Arial/Times.
Bez nich szerokości kolumn i podział stron w PDF będą inne niż w Excelu.

Uruchamiaj **jeden proces** uvicorn (bez `--workers`) – limit równoległości jest w procesie.
Zlecenia trwające w chwili restartu przepadają; Django pozwoli je ponowić po `DOC_CONVERTER_STALE_MINUTES`.

## Testy

```powershell
.\venv\Scripts\pip install -r requirements-dev.txt
.\venv\Scripts\python -m pytest -q
```

Test z prawdziwym LibreOffice uruchamia się tylko, gdy LibreOffice jest zainstalowany.
Testy kodu DataMatrix renderują PDF (pypdfium2) i odczytują kod dekoderem (zxing-cpp) – to tylko zależności testowe.
