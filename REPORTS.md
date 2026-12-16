# Report generator

Open **Platform Desk → Reports** or `/reports` using a Platform Desk account. For local Vite development, set `VITE_BOOKS_API_BASE_URL` to your FastAPI URL (such as `http://127.0.0.1:8000`). Preview, print, and export run in the browser using Stimulsoft scripts served with the Vite build. The Stimulsoft license is optional in trial mode. To apply a license, set `VITE_STIMULSOFT_LICENSE_KEY` and rebuild the frontend.

The outpatient starter report queries booking counts from the same database configured for outpatient appointments (`OP_APPOINTMENTS_DB`, or `TriSki.db` by default). Its totals cover the outpatient register. The selected book supplies the display name from `Profile.db`. Each row contains a date, doctor, booking status, and count. Patient names and contact details are excluded.

The five report endpoints are under `/api/reports`. `/list` returns the report registry, `/template/{name}` loads or saves a template, `/data/{id}` queries the database, and `/schema/{id}` returns fictional sample rows for the designer. The starter supports date range, doctor name, and status. It has no department column in its source table.

Set `EMEDIX_REPORT_ADMIN_KEY` on the backend to enable saves and enter that key in the designer before selecting Save. Keep it out of Vite configuration. The API saves overrides atomically to `Data/report_templates/` and loads the bundled template when no override is present.

## Add a report

1. Write a parameterized query in `app/services/report_service.py` using the existing read-only database helpers. Return flat dictionaries with consistent column names and types.
2. Design an MRT using sample rows for those columns. Register them under `ReportData`, and place the `.mrt` file in `app/report_templates/`.
3. Add a `ReportDefinition` to `REPORTS` with the query, sample record, template filename, and filter metadata. Check the schema endpoint and preview with both matching and empty results.

## Desktop packaging

This checkout has no PyInstaller spec. In the desktop build definition, bundle `medics_backend/app/report_templates/*.mrt` with destination `app/report_templates` and include the complete frontend Vite `dist`. The reporting service reads bundled templates from `sys._MEIPASS/app/report_templates` in frozen builds. It saves overrides in `Data/report_templates` below `EMEDIX_PROJECT_ROOT` or next to the executable when packaged. The API process needs write access to that external folder for designer saves.
