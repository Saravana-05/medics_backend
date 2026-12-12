# Medics Catalog API

FastAPI + PostgreSQL backend for the three catalogs the OP Desk frontend
(`medics_frontend`) currently reads from static JSON — Drugs, Services, and
Lab Test Groups. Full CRUD + search, so the frontend's "New Drug" / "New
Service" / "New Lab Test Group" flows can create rows that persist in
Postgres instead of the bundled JSON files.

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
copy .env.example .env          # then edit DATABASE_URL with your real Postgres credentials
```

Create the database (once), then apply migrations:

```bash
createdb medics                 # or: psql -U postgres -c "CREATE DATABASE medics;"
alembic upgrade head
```

Run the API:

```bash
uvicorn app.main:app --reload --port 8000
```

Interactive docs: http://localhost:8000/docs

## Endpoints

| Resource        | Base path              | Notes                                              |
|------------------|-------------------------|-----------------------------------------------------|
| Drugs            | `/api/drugs`            | `{ id, name, created_at, updated_at }`               |
| Services         | `/api/services`         | same shape as Drugs                                  |
| Lab Test Groups  | `/api/lab-test-groups`  | `{ id, title, doctor, tests: string[], ... }`        |

Each resource supports:
- `GET    /api/<resource>?search=&skip=&limit=` — list, optional case-insensitive name/title search
- `GET    /api/<resource>/{id}` — fetch one
- `POST   /api/<resource>` — create
- `PUT    /api/<resource>/{id}` — update
- `DELETE /api/<resource>/{id}` — delete

`POST`/`PUT` bodies for Drugs/Services: `{ "name": "..." }`.
`POST`/`PUT` body for Lab Test Groups: `{ "title": "...", "doctor": "...", "tests": ["Test A", "Test B"] }` — `tests` is the full ordered list; PUT replaces it wholesale.

## Business Credentials

`GET /api/v1/business-credentials/{section}` loads a section and its revision.
Use that revision with `PUT` to save changes. Stale revisions return HTTP 409.

| Section | SQLite tables |
| --- | --- |
| `legal` | `Firm_Profile`, `Legal_Persons` |
| `print-entities` | `Print_Entity` |
| `print-formats` | `Print_Format` |
| `registrations` | `Reg_And_License`, `Renewals` |

Set `EMEDIX_BUSINESS_CREDENTIALS_DB` to the full SQLite path to override the
configured `TriSki.db` template. Constitution and renewal drafts are stored
in the same database and scoped to the browser that created them.

## CORS

`CORS_ORIGINS` in `.env` is a comma-separated allow-list. Defaults to the
Vite dev server origins (`http://localhost:5173`, `http://127.0.0.1:5173`).

## Adding new tables later

1. Add a model in `app/models/`, register it in `app/models/__init__.py`.
2. Add Pydantic schemas in `app/schemas/`.
3. Add a router in `app/routers/` (reuse `make_catalog_router` from
   `app/routers/catalog.py` if it's a simple name-only catalog like Drugs/Services).
4. `alembic revision --autogenerate -m "..."` then `alembic upgrade head`.
