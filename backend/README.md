# Backend developer setup

This guide sets up the backend on Windows using PowerShell. Run backend commands from the `backend` directory.

## 1. Check for Python

Open PowerShell and check whether Python and the Python launcher are available:

```powershell
py --version
python --version
```

The backend requires Python 3.11 or newer (and below 4.0). If neither command works, install Python before continuing:

1. Download a current 64-bit Windows installer from [python.org/downloads/windows](https://www.python.org/downloads/windows/).
2. Run the installer. On its first screen, select **Add python.exe to PATH**. Install the Python launcher if the installer offers that option.
3. Finish the installation, open a **new** PowerShell window, and run the version checks above again.

## 2. Install Poetry with its official installer

Poetry is installed as a standalone tool here, not with `pip`. In PowerShell, run the official installer:

```powershell
(Invoke-WebRequest -Uri https://install.python-poetry.org -UseBasicParsing).Content | py -
```

Close and reopen PowerShell, then check:

```powershell
poetry --version
```

If PowerShell says `poetry` is not recognized, add Poetry's Scripts directory to your **user** `Path`:

1. Press **Win+R**, enter `sysdm.cpl`, and press Enter.
2. Open **Advanced** > **Environment Variables**.
3. Under **User variables**, select `Path` > **Edit** > **New**.
4. Add `%APPDATA%\Python\Scripts` (or the Scripts directory printed by the installer if it differs), then confirm all dialogs.
5. Open a new PowerShell window and run `poetry --version` again.

To make Poetry available only in the current PowerShell window, you can instead run:

```powershell
$env:Path += ";" + (Join-Path $env:APPDATA "Python\Scripts")
poetry --version
```

## 3. Enter the backend and install dependencies

From the repository root, change to the backend directory. Replace the example path with the location where you cloned the repository:

```powershell
cd C:\path\to\mlkem_pqc\backend
```

The repository configures Poetry to create its virtual environment in `backend\.venv`. Install from the committed lock file:

```powershell
poetry install
```

This installs the backend dependencies and the default development dependency group, including pytest. If you have intentionally installed without development dependencies and need to add them, run:

```powershell
poetry install --with dev
```

Check which virtual environment Poetry is using:

```powershell
poetry env info
```

You do not need to activate the environment to use it; prefix Python tools with `poetry run`.

## 4. Configure the backend

From the `backend` directory, copy the provided template to a new `.env` file. This keeps local settings separate from the shared example. The command below leaves an existing `.env` untouched:

```powershell
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
} else {
    Write-Host ".env already exists; leaving it unchanged."
}
```

Open the new file and fill in the `DATABASE_URL` value:

```powershell
notepad .env
```

Use the appropriate database URL for this project. The example file describes the expected Supabase session-pooler URL format. If you do not know which development database URL to use, ask another developer on the project; do not guess or commit the real URL.

Keep the real connection URL private. `.env` is ignored by Git. The backend adapts `postgresql://` URLs for its async PostgreSQL driver.

If you do not have a database URL yet, you can leave `DATABASE_URL` empty temporarily. The server and docs can start, and tests that do not need a database can run; database-backed routes will not work and database-dependent tests will be skipped.

For database-backed development, create the backend tables first. From `backend`, apply every SQL file in `backend/migrations` in name order:

```powershell
poetry run python scripts/setup_db.py
```

The script records applied files in a `schema_migrations` table, so running it again only applies new files; `--status` lists applied and pending files without changing anything. `migrations/20261112_base_schema.sql` creates the enums, the 8 tables, their indexes and the default gateway policy, as specified in the team's Design Documentation; later files build on it. Add schema changes as new `YYYYMMDD_description.sql` files rather than editing applied ones.

Verify the connection and expected tables:

```powershell
poetry run python scripts/check_db.py
```

Once the tables exist, populate or refresh the development sample data with:

```powershell
poetry run python scripts/seed_dummy.py
```

Use a development database for this script and for the tests; tests can make changes to database-backed records.

## 5. Start the API server

From `backend`, run:

```powershell
poetry run uvicorn app.main:app --reload --host 127.0.0.1 --port 5000
```

Open the interactive API documentation at [http://127.0.0.1:5000/docs](http://127.0.0.1:5000/docs). Stop the server with **Ctrl+C**.

WebSocket endpoints do not appear on that page. The gateway connects to `/ws/gateway` ([docs/gateway-cloud-contract.md](../docs/gateway-cloud-contract.md)), and dashboards listen on `/ws/dashboard` ([docs/dashboard-websocket.md](../docs/dashboard-websocket.md)).

With an empty `DATABASE_URL`, the server and documentation can start, but endpoints that query the database will not work. Configure a reachable database to use those endpoints.

## 6. Run the tests

In a second PowerShell window, change to the backend directory and run the test suite:

```powershell
cd C:\path\to\mlkem_pqc\backend
poetry run pytest
```

When `DATABASE_URL` is empty, database-dependent tests are skipped; the remaining tests still run. To run those tests, set `DATABASE_URL` in `backend\.env` to a reachable database. Some tests expect database records and may skip cases when the expected device state is not present.
