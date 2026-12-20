# Contributing

Thanks for your interest! Contributions are welcome under the project's [MIT License](LICENSE). By submitting a pull
request, you agree that your contribution is licensed under the same terms. Only submit code you have the right to
license this way.

## Development setup

```bat
kurulum.bat                      :: venv + Python packages + npm install
baslat.bat                       :: backend (8000) + frontend (5173)
```

Manual setup:

```bash
python -m venv backend/.venv
backend/.venv/Scripts/pip install -r backend/requirements.txt    # Windows; use bin/ on macOS/Linux
cd frontend && npm install
```

Run commands from the project root, because modules are imported with the `backend.` prefix.

## Before you submit

```bat
backend\.venv\Scripts\python -m pip install pyflakes
backend\.venv\Scripts\python -m pyflakes backend teshis.py
cd frontend && npx tsc -b && npm run build
```

The same checks run on every push via `.github/workflows/ci.yml`.

## Guidelines

- **API changes:** the backend ↔ frontend contract lives in [`API_CONTRACT.md`](API_CONTRACT.md) and
  `frontend/src/lib/api.ts`. Update both when you change an endpoint.
- **UI text:** add every key to both `frontend/src/i18n/en.json` and `frontend/src/i18n/tr.json`.
- **Database:** when adding a column, add it to `_COLUMN_MIGRATIONS` in `backend/database.py` so that existing
  databases are upgraded automatically.
- **Dependencies:**
  - Prefer permissively licensed packages (MIT/BSD/Apache/ISC).
  - Do not add copyleft (GPL/AGPL) packages as required dependencies.
  - Add every new dependency to [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).
- **Secrets:** never put API keys, tokens or passwords in code, logs, tests or commits.
- **Language:** documentation is in English. Existing code comments are mostly Turkish; new comments may be in English.
