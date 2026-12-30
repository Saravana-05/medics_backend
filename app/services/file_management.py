"""Persistent settings, Windows integrations, and backup history for file-management screens."""
import ctypes
from ctypes import wintypes
import gc
import json
import os
import re
import subprocess
from contextlib import closing
from datetime import date, datetime
from hmac import compare_digest
from pathlib import Path, PureWindowsPath
from time import monotonic, sleep

from app.core.local_libsql import DatabaseError
from app.services import book_archive as archive
from app.services import book_service as books

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4
SEM_FAILCRITICALERRORS = 0x0001

_BACKUP_HISTORY_EXTRA_COLUMNS = (
    ("backup_scope", "TEXT NOT NULL DEFAULT 'current_book'"),
    ("business_name", "TEXT NOT NULL DEFAULT ''"),
    ("financial_period", "TEXT NOT NULL DEFAULT ''"),
    ("backup_datetime", "TEXT NOT NULL DEFAULT ''"),
    ("last_data_dt", "TEXT"),
    ("file_mtime", "REAL"),
    ("file_size", "INTEGER"),
    ("data_list_json", "TEXT"),
    ("created_at", "TEXT"),
)

_schema_initialized = False


def _ensure_backup_history_schema(db):
    """Create or migrate backup_history, retaining active records."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    changed = False
    if "backup_history" not in tables:
        db.execute(
            """CREATE TABLE IF NOT EXISTS backup_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                backup_scope TEXT NOT NULL DEFAULT 'current_book',
                book_code TEXT NOT NULL DEFAULT '',
                business_name TEXT NOT NULL DEFAULT '',
                financial_period TEXT NOT NULL DEFAULT '',
                drive TEXT NOT NULL,
                destination_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                backup_user TEXT NOT NULL DEFAULT 'Admin',
                backup_datetime TEXT NOT NULL DEFAULT '',
                last_data_dt TEXT,
                file_mtime REAL,
                file_size INTEGER,
                status TEXT NOT NULL DEFAULT 'No Information',
                data_list_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        return True

    cols = {row["name"] for row in db.execute("PRAGMA table_info(backup_history)")}
    for col_name, col_def in _BACKUP_HISTORY_EXTRA_COLUMNS:
        if col_name not in cols:
            db.execute(f"ALTER TABLE backup_history ADD COLUMN {col_name} {col_def}")
            cols.add(col_name)
            changed = True

    if "backup_type" in cols:
        res = db.execute(
            "UPDATE backup_history SET backup_scope = CASE "
            "WHEN LOWER(COALESCE(backup_type, '')) LIKE '%all%' THEN 'all_data' ELSE 'current_book' END "
            "WHERE backup_scope IS NULL OR backup_scope = ''"
        )
        changed = changed or bool(res.rowcount)
    if "company_name" in cols:
        res = db.execute(
            "UPDATE backup_history SET business_name = company_name "
            "WHERE business_name IS NULL OR business_name = ''"
        )
        changed = changed or bool(res.rowcount)
    res = db.execute(
        "UPDATE backup_history SET financial_period = COALESCE("
        "(SELECT b.financial_year FROM books b WHERE b.book_code = backup_history.book_code), '') "
        "WHERE (financial_period IS NULL OR financial_period = '') AND COALESCE(book_code, '') <> ''"
    )
    changed = changed or bool(res.rowcount)
    if "date_time" in cols:
        res = db.execute(
            "UPDATE backup_history SET backup_datetime = date_time "
            "WHERE backup_datetime IS NULL OR backup_datetime = ''"
        )
        changed = changed or bool(res.rowcount)
    res = db.execute(
        "UPDATE backup_history SET created_at = COALESCE(NULLIF(backup_datetime, ''), CURRENT_TIMESTAMP) "
        "WHERE created_at IS NULL OR created_at = ''"
    )
    changed = changed or bool(res.rowcount)
    res = db.execute("DELETE FROM backup_history WHERE status = 'Overwritten'")
    changed = changed or bool(res.rowcount)
    res = db.execute("UPDATE backup_history SET status = 'No Information' WHERE status IN ('Missing', 'Unavailable')")
    changed = changed or bool(res.rowcount)
    return changed


def initialize():
    global _schema_initialized
    with books._active_lock, closing(books.connect_existing(books.PROFILE_DB)) as db:
        columns = {row["name"] for row in db.execute("PRAGMA table_info(books)")}
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        changed = "is_hidden" not in columns or not {"app_meta", "backup_history"}.issubset(tables)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if "is_hidden" not in columns:
                db.execute("ALTER TABLE books ADD COLUMN is_hidden INTEGER NOT NULL DEFAULT 0")
                if "hidden" in columns:
                    db.execute("UPDATE books SET is_hidden=1 WHERE hidden=1")
            db.execute("CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO app_meta VALUES ('super_password','')")
            history_changed = _ensure_backup_history_schema(db)
            changed = changed or history_changed
        if changed:
            books.sync_profile_mirror()
    _schema_initialized = True


def _ensure_ready_schema():
    if not _schema_initialized:
        initialize()


def metadata(key):
    with closing(books.connect_existing(books.PROFILE_DB, "ro")) as db:
        row = db.execute("SELECT value FROM app_meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def remember(key, code):
    with books._active_lock, closing(books.connect_existing(books.PROFILE_DB)) as db:
        with db:
            db.execute("INSERT INTO app_meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, code))
        books.sync_profile_mirror()


def password_valid(password):
    return compare_digest((metadata("super_password") or "").encode(), password.encode())


def parse_date(value):
    error_message = "Enter a valid calendar date with a four-digit year from 1900 to 9999."
    try:
        if re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", value):
            parsed = datetime.strptime(value, "%d/%m/%Y").date()
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            parsed = date.fromisoformat(value)
        else:
            raise ValueError
        if parsed.year < 1900:
            raise ValueError
        return parsed
    except ValueError as error:
        raise ValueError(error_message) from error


def book_settings(financial_year, from_date, to_date, start_date):
    if from_date is not None:
        first = parse_date(from_date)
    else:
        books._year_prefix(financial_year or "")
        first = parse_date(f"{financial_year[:4]}-04-01")
    end_year = first.year + (first.month >= 4)
    if end_year > 9999:
        raise ValueError("The financial period must end by 31 March 9999.")
    last = date(end_year, 3, 31)
    year = f"{end_year - 1:04d}-{end_year:04d}"
    if financial_year is not None and financial_year != year:
        raise ValueError("Financial year must match the From Date.")
    start = parse_date(start_date) if start_date is not None else first
    if to_date is not None and parse_date(to_date) != last:
        raise ValueError(f"To Date must be 31/03/{end_year}.")
    if not first <= start <= last:
        raise ValueError("Start Date must be within the financial period")
    return year, first.isoformat(), last.isoformat(), start.isoformat()


def _normalize_drive_letter(value):
    letter = (value or "").strip().rstrip("\\:").upper()
    if len(letter) != 1 or not ("A" <= letter <= "Z"):
        raise ValueError("Enter a single drive letter, such as D")
    return letter


def list_mounted_drives():
    """Detect mounted Windows fixed and removable drives using Win32 APIs."""
    src_drive = archive.source_drive()
    drives = [{
        "letter": "SERVER", "drive": "Server", "root": str(archive.backup_root("SERVER")),
        "label": "Server", "is_removable": False,
    }]
    if archive.server_backup_mode():
        return {"source_drive": src_drive, "drives": drives}
    if os.name == "nt":
        kernel32 = ctypes.windll.kernel32
        kernel32.GetLogicalDriveStringsW.argtypes = (wintypes.DWORD, wintypes.LPWSTR)
        kernel32.GetLogicalDriveStringsW.restype = wintypes.DWORD
        kernel32.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
        kernel32.GetDriveTypeW.restype = wintypes.UINT
        kernel32.GetVolumeInformationW.argtypes = (
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPWSTR,
            wintypes.DWORD,
        )
        kernel32.GetVolumeInformationW.restype = wintypes.BOOL
        kernel32.SetThreadErrorMode.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
        kernel32.SetThreadErrorMode.restype = wintypes.BOOL

        needed = kernel32.GetLogicalDriveStringsW(0, None)
        buf = ctypes.create_unicode_buffer(max(needed + 2, 512))
        written = kernel32.GetLogicalDriveStringsW(len(buf), buf)
        roots = [item for item in "".join(buf[:written]).split("\x00") if item]

        prev_mode = wintypes.DWORD(0)
        mode_changed = bool(kernel32.SetThreadErrorMode(SEM_FAILCRITICALERRORS, ctypes.byref(prev_mode)))
        try:
            for root in roots:
                dtype = kernel32.GetDriveTypeW(root)
                if dtype not in (DRIVE_FIXED, DRIVE_REMOVABLE, DRIVE_REMOTE):
                    continue
                vol_buf = ctypes.create_unicode_buffer(261)
                fs_buf = ctypes.create_unicode_buffer(261)
                vol_ok = kernel32.GetVolumeInformationW(
                    root, vol_buf, len(vol_buf), None, None, None, fs_buf, len(fs_buf)
                )
                if (not vol_ok and dtype != DRIVE_REMOTE) or not os.path.isdir(root):
                    continue
                letter = root[0].upper()
                drives.append(
                    {
                        "letter": letter,
                        "drive": f"{letter}:",
                        "root": root,
                        "drive_type": {DRIVE_REMOVABLE: "removable", DRIVE_REMOTE: "network"}.get(dtype, "fixed"),
                        "type_code": int(dtype),
                        "label": vol_buf.value.strip(),
                        "file_system": fs_buf.value.strip(),
                        "is_removable": dtype == DRIVE_REMOVABLE,
                    }
                )
        finally:
            if mode_changed:
                kernel32.SetThreadErrorMode(prev_mode, None)
    return {"source_drive": src_drive, "drives": drives}


def _require_mounted_drive(target_drive):
    letter = "SERVER" if target_drive == "SERVER" else _normalize_drive_letter(target_drive)
    mounted = {item["letter"]: item for item in list_mounted_drives()["drives"]}
    if letter not in mounted:
        raise FileNotFoundError(f"Drive {letter}: is unavailable or unplugged")
    return mounted[letter]


def _all_books_manifest(db):
    """Return active books sorted A-Z by business name and newest-first by period."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(books)")}
    where = "WHERE is_deleted = 0"
    if "is_hidden" in columns:
        where += " AND is_hidden = 0"
    rows = db.execute(
        f"SELECT book_code, company_name, financial_year FROM books {where}"
    ).fetchall()
    items = [
        {
            "book_code": row["book_code"],
            "business_name": row["company_name"],
            "financial_period": row["financial_year"],
        }
        for row in rows
    ]
    items.sort(key=lambda item: (item["financial_period"], item["book_code"]), reverse=True)
    items.sort(key=lambda item: item["business_name"].strip().casefold())
    books_count = len({item["business_name"].strip().casefold() for item in items if item["business_name"].strip()})
    return items, books_count, len(items)


def _check_db_ready(db_path):
    """Checkpoint WAL and confirm no active write lock blocks backup."""
    if not Path(db_path).is_file():
        raise FileNotFoundError(f"Database file is missing: {Path(db_path).name}")
    try:
        with closing(books.connect_existing(db_path)) as connection:
            connection.execute("PRAGMA busy_timeout=200")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("ROLLBACK")
            mode_row = connection.execute("PRAGMA journal_mode").fetchone()
            if mode_row and str(mode_row[0]).lower() == "wal":
                # An external read viewer (e.g., DBeaver) may prevent WAL truncation
                # without holding a write lock; VACUUM INTO still includes committed WAL data.
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        gc.collect()


def data_status(ready):
    source = archive.source_drive()
    location = "Server" if source == "SERVER" else f"{source}-Drive"
    state = "Closed & Ready" if ready else "Open & Not Ready"
    return {"ready": ready, "source_drive": source, "status_text": f"Installed {location} Data {state}"}


def backup_status(scope="current_book", code=None):
    _ensure_ready_schema()
    if scope not in ("current_book", "all_data"):
        raise ValueError("Invalid backup scope")

    with books._active_lock, closing(books.connect_existing(books.PROFILE_DB, "ro")) as db:
        manifest, books_count, periods_count = _all_books_manifest(db)
        book = books.get_book(db, code) if scope == "current_book" else None
        all_rows = [books.get_book(db, item["book_code"]) for item in manifest] if scope == "all_data" else []

    try:
        with books._active_lock:
            if scope == "current_book":
                books.wait_for_book_connections(code, timeout=0.5)
                target_paths = [books.company_path(book)]
                book_paths_count = 1
            else:
                books.wait_for_all_book_connections(timeout=0.5)
                seen = set()
                target_paths = [books.PROFILE_DB]
                seen.add(str(books.PROFILE_DB.resolve()).casefold())
                book_paths_count = 0
                for row_book in all_rows:
                    db_path = books.company_path(row_book)
                    key = str(db_path.resolve()).casefold()
                    if key not in seen:
                        seen.add(key)
                        target_paths.append(db_path)
                        book_paths_count += 1
                for folder in sorted(books.DATA_DIR.glob("*")):
                    folder_code = folder.name
                    if not books.BOOK_CODE.fullmatch(folder_code) or not folder.is_dir():
                        continue
                    candidate = folder / f"{folder_code}.db"
                    if candidate.is_file():
                        key = str(candidate.resolve()).casefold()
                        if key not in seen:
                            seen.add(key)
                            target_paths.append(candidate)
                            book_paths_count += 1
            for path in target_paths:
                _check_db_ready(path)
        ready = True
        message = (
            "Software Location & Data Status verified. Active book database closed and ready for backup."
            if scope == "current_book"
            else f"Software Location & Data Status verified. Profile.db and {book_paths_count} book database(s) closed and ready for backup."
        )
    except (OSError, ValueError, RuntimeError, DatabaseError) as error:
        ready = False
        detail = str(error)
        if "locked" in detail.lower() or "busy" in detail.lower():
            message = (
                "Another session or program is actively writing to the database. Close active writes and click Refresh."
            )
        else:
            message = detail

    payload = {
        "scope": scope,
        **data_status(ready),
        "books_count": books_count,
        "periods_count": periods_count,
        "message": message,
        "reason": None if ready else message,
    }
    if book is not None:
        payload.update(
            {
                "book_code": book["book_code"],
                "company_name": book["company_name"],
                "financial_year": book["financial_year"],
            }
        )
    return payload


def _format_history_row(row):
    item = dict(row)
    status = item.get("status")
    if status not in ("Last & Live", "Overwritten"):
        status = "No Information"
    backup_scope = item.get("backup_scope") or (
        "all_data" if "all" in (item.get("backup_type") or "").lower() else "current_book"
    )
    business_name = item.get("business_name") or item.get("company_name") or ""
    backup_datetime = item.get("backup_datetime") or item.get("date_time") or ""
    drive = (item.get("drive") or "").strip().rstrip(":\\").upper()
    return {
        "id": item["id"],
        "backup_scope": backup_scope,
        "book_code": item.get("book_code") or "",
        "business_name": business_name,
        "financial_period": item.get("financial_period") or "",
        "drive": drive,
        "destination_path": item.get("destination_path") or "",
        "file_name": item.get("file_name") or "",
        "backup_user": item.get("backup_user") or "Admin",
        "backup_datetime": backup_datetime,
        "date_time": backup_datetime,
        "last_data_dt": item.get("last_data_dt") or "",
        "file_mtime": item.get("file_mtime"),
        "file_size": item.get("file_size"),
        "status": status,
        "data_list_json": item.get("data_list_json"),
        "created_at": item.get("created_at") or backup_datetime,
    }


def _query_history_rows(db, scope, code=None):
    query = "SELECT * FROM backup_history WHERE backup_scope=? AND status IS NOT 'Overwritten'"
    params = [scope]
    if scope == "current_book":
        query += " AND book_code=?"
        params.append(code)
    rows = db.execute(query + " ORDER BY id DESC", tuple(params))
    latest = {}
    for row in rows:
        item = _format_history_row(row)
        drive = item["drive"] or PureWindowsPath(item["destination_path"]).drive[:1].upper()
        if drive not in latest or (latest[drive]["status"] != "Last & Live" and item["status"] == "Last & Live"):
            latest[drive] = item
    return sorted(latest.values(), key=lambda item: item["id"], reverse=True)


def backup_zip_accessible(path):
    try:
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            stream.read(1)
        return True
    except OSError:
        return False


def _check_history_files(rows):
    mounted = {item["letter"] for item in list_mounted_drives()["drives"]}
    updates = []
    for row in rows:
        folder = Path(row["destination_path"])
        drive = row["drive"] or PureWindowsPath(str(folder)).drive[:1].upper()
        available = drive in mounted and backup_zip_accessible(folder / row["file_name"])
        status = "Last & Live" if available else "No Information"
        if row["status"] != status:
            updates.append((status, row["id"]))
            row["status"] = status
    return updates


def history(scope="current_book", code=None):
    _ensure_ready_schema()
    if scope not in ("current_book", "all_data"):
        raise ValueError("Invalid backup scope")
    with closing(books.connect_existing(books.PROFILE_DB, "ro")) as db:
        rows = _query_history_rows(db, scope, code)
    _check_history_files(rows)
    return rows


def _last_data_date(book_codes):
    latest = None
    for code in book_codes:
        with books.company_connection(code) as (_, db):
            columns = {row["name"] for row in db.execute("PRAGMA table_info(company_info)")}
            if "current_date" not in columns:
                continue
            row = db.execute("SELECT company_info.current_date FROM company_info WHERE book_code=?", (code,)).fetchone()
            if not row or not row["current_date"]:
                continue
            try:
                working_date = parse_date(row["current_date"].strip())
            except ValueError:
                continue
            if latest is None or working_date > latest:
                latest = working_date
    return latest.strftime("%d/%m/%Y") if latest else None


def _record_backup_history(
    *,
    backup_scope,
    book_code,
    business_name,
    financial_period,
    drive,
    destination_path,
    file_name,
    backup_user,
    backup_datetime,
    last_data_dt,
    file_mtime,
    file_size,
    data_list_json=None,
):
    norm_dest = os.path.normpath(destination_path)
    full_zip = os.path.join(norm_dest, file_name)
    created_at = backup_datetime
    with closing(books.connect_existing(books.PROFILE_DB)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM backup_history WHERE status = 'Overwritten'")
        location = "backup_scope=? AND UPPER(RTRIM(TRIM(drive), ':\\'))=?"
        params = (backup_scope, drive)
        if backup_scope == "current_book":
            location += " AND book_code=?"
            params += (book_code,)
        previous = db.execute(
            "SELECT * FROM backup_history WHERE " + location + " AND status='Last & Live' ORDER BY id DESC LIMIT 1",
            params,
        ).fetchone()
        db.execute("DELETE FROM backup_history WHERE " + location, params)
        cols = {row["name"] for row in db.execute("PRAGMA table_info(backup_history)")}
        values = {
            "backup_scope": backup_scope,
            "book_code": book_code,
            "business_name": business_name,
            "financial_period": financial_period,
            "drive": drive,
            "destination_path": norm_dest,
            "file_name": file_name,
            "backup_user": backup_user,
            "backup_datetime": backup_datetime,
            "last_data_dt": last_data_dt,
            "file_mtime": file_mtime,
            "file_size": file_size,
            "status": "Last & Live",
            "data_list_json": data_list_json,
            "created_at": created_at,
        }
        # Populate legacy columns if this Profile.db was migrated from the initial table definition.
        legacy = {
            "company_name": business_name,
            "backup_type": "All Data" if backup_scope == "all_data" else "Current Book",
            "date_time": backup_datetime,
            "zip_path": full_zip,
        }
        for key, val in legacy.items():
            if key in cols:
                values[key] = val

        insert_cols = [col for col in values if col in cols]
        placeholders = ",".join("?" for _ in insert_cols)
        cursor = db.execute(
            f"INSERT INTO backup_history ({','.join(insert_cols)}) VALUES ({placeholders})",
            tuple(values[col] for col in insert_cols),
        )
        inserted = db.execute("SELECT * FROM backup_history WHERE id=?", (cursor.lastrowid,)).fetchone()
    books.sync_profile_mirror()
    overwritten = _format_history_row(previous) if previous is not None else None
    if overwritten:
        overwritten["status"] = "Overwritten"
    return _format_history_row(inserted), overwritten


def backup(code, drive, user):
    _ensure_ready_schema()
    mounted = _require_mounted_drive(drive)
    with books._active_lock:
        status = backup_status("current_book", code)
        if not status["ready"]:
            raise ValueError(status["message"])
        last_data_dt = _last_data_date([code])
        result = archive.backup_book(code, mounted["letter"])
        final_zip = Path(result["backup_zip_path"])
        file_mtime = os.path.getmtime(final_zip)
        file_size = os.path.getsize(final_zip)
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        record, overwritten = _record_backup_history(
            backup_scope="current_book",
            book_code=code,
            business_name=status["company_name"],
            financial_period=status["financial_year"],
            drive=mounted["letter"],
            destination_path=str(final_zip.parent),
            file_name=final_zip.name,
            backup_user=(user or "").strip() or "Admin",
            backup_datetime=now_iso,
            last_data_dt=last_data_dt,
            file_mtime=file_mtime,
            file_size=file_size,
            data_list_json=None,
        )
    return {
        **result,
        "destination_path": str(final_zip.parent),
        "file_name": final_zip.name,
        "backup_datetime": now_iso,
        "file_mtime": file_mtime,
        "file_size": file_size,
        "record": record,
        "overwritten_record": overwritten,
    }


def backup_all(drive, user="Admin"):
    _ensure_ready_schema()
    mounted = _require_mounted_drive(drive)
    with books._active_lock:
        status = backup_status("all_data")
        if not status["ready"]:
            raise ValueError(status["message"])
        with closing(books.connect_existing(books.PROFILE_DB, "ro")) as db:
            data_list, books_count, periods_count = _all_books_manifest(db)
        last_data_dt = _last_data_date(item["book_code"] for item in data_list)
        result = archive.backup_all_books(mounted["letter"])
        final_zip = Path(result["backup_zip_path"])
        file_mtime = os.path.getmtime(final_zip)
        file_size = os.path.getsize(final_zip)
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")
        record, overwritten = _record_backup_history(
            backup_scope="all_data",
            book_code="",
            business_name=f"{books_count} Books",
            financial_period=f"{periods_count} Periods",
            drive=mounted["letter"],
            destination_path=str(final_zip.parent),
            file_name=final_zip.name,
            backup_user=(user or "").strip() or "Admin",
            backup_datetime=now_iso,
            last_data_dt=last_data_dt,
            file_mtime=file_mtime,
            file_size=file_size,
            data_list_json=json.dumps(data_list),
        )
    return {
        **result,
        "destination_path": str(final_zip.parent),
        "file_name": final_zip.name,
        "backup_datetime": now_iso,
        "file_mtime": file_mtime,
        "file_size": file_size,
        "books_count": books_count,
        "periods_count": periods_count,
        "data_list": data_list,
        "record": record,
        "overwritten_record": overwritten,
    }


def refresh_history(scope="current_book", code=None):
    _ensure_ready_schema()
    if scope not in ("current_book", "all_data"):
        raise ValueError("Invalid backup scope")

    with books._active_lock, closing(books.connect_existing(books.PROFILE_DB)) as db:
        rows = _query_history_rows(db, scope, code)
        updates = _check_history_files(rows)
        if updates:
            with db:
                db.execute("BEGIN IMMEDIATE")
                for new_status, row_id in updates:
                    db.execute("UPDATE backup_history SET status=? WHERE id=?", (new_status, row_id))
            books.sync_profile_mirror()

    live_count = sum(row["status"] == "Last & Live" for row in rows)
    no_information_count = len(rows) - live_count
    summary = {
        "checked_locations": len(rows),
        "live_count": live_count,
        "overwritten_count": 0,
        "no_information_count": no_information_count,
        "updated_count": len(updates),
    }
    message = (
        f"History refreshed: {summary['checked_locations']} location(s) checked "
        f"({live_count} Last & Live, 0 Overwritten, {no_information_count} No Information)."
    )
    return {"records": rows, "summary": summary, "message": message}


def _open_explorer_foreground(path):
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.BringWindowToTop.argtypes = (wintypes.HWND,)
    user32.SetWindowPos.argtypes = (
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
    )
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    def explorer_windows():
        windows = {}

        @callback_type
        def collect(hwnd, _):
            class_name = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, class_name, len(class_name))
            if class_name.value == "CabinetWClass" and user32.IsWindowVisible(hwnd):
                title = ctypes.create_unicode_buffer(1024)
                user32.GetWindowTextW(hwnd, title, len(title))
                windows[hwnd] = title.value.casefold()
            return True

        user32.EnumWindows(collect, 0)
        return windows

    existing = explorer_windows()
    os.startfile(path)

    basename = os.path.basename(path).casefold()
    full_fold = path.casefold()
    exact_titles = {basename, full_fold, f"{basename} - file explorer", f"{full_fold} - file explorer"}

    def match_explorer(visible):
        for handle, title in visible.items():
            if title in exact_titles or title.startswith(f"{basename} ") or title.startswith(f"{full_fold} "):
                return handle
        return next((handle for handle in visible if handle not in existing), None)

    deadline = monotonic() + 2.0
    hwnd = None
    while True:
        visible = explorer_windows()
        hwnd = match_explorer(visible)
        if hwnd or monotonic() >= deadline:
            break
        sleep(0.08)

    if not hwnd:
        return False

    foreground = user32.GetForegroundWindow()
    foreground_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    current_thread = kernel32.GetCurrentThreadId()
    attached = bool(
        foreground_thread
        and foreground_thread != current_thread
        and user32.AttachThreadInput(current_thread, foreground_thread, True)
    )
    try:
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        if user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0003):
            user32.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, 0x0003)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(current_thread, foreground_thread, False)
    return True


def _expected_backup_zip(scope, drive_letter, code=None):
    if scope == "all_data":
        return archive.all_backup_path(drive_letter)
    if scope == "current_book":
        if not code:
            raise ValueError("Select an active book first")
        return archive.archive_path(code, drive_letter)
    raise ValueError("Invalid backup scope")


def open_folder(folder, scope=None, code=None):
    if archive.server_backup_mode():
        expected = _expected_backup_zip(scope, "SERVER", code).parent
        if Path(folder) != expected:
            raise ValueError("Destination must match the configured backup folder")
        expected.mkdir(parents=True, exist_ok=True)
        return {"opened": False, "path": str(expected), "foregrounded": False}
    if os.name != "nt":
        raise ValueError("Opening the backup folder requires Windows.")
    norm_path = os.path.normpath(folder)
    supplied = Path(norm_path)
    if not supplied.is_absolute() or not supplied.drive:
        raise ValueError("Provide an absolute Windows backup destination path")
    mounted = _require_mounted_drive(supplied.drive)

    if scope is None:
        all_dir = archive.all_backup_path(mounted["letter"]).parent
        if supplied == all_dir:
            scope = "all_data"
        elif code:
            scope = "current_book"
        else:
            raise ValueError("Invalid backup destination path")

    expected_dir = _expected_backup_zip(scope, mounted["letter"], code).parent
    if supplied != expected_dir:
        raise ValueError("Destination must match the configured backup folder")

    os.makedirs(norm_path, exist_ok=True)
    foregrounded = _open_explorer_foreground(norm_path)
    return {"opened": True, "path": norm_path, "foregrounded": foregrounded}


def backup_download_available(scope, code, target_drive):
    try:
        return backup_zip_accessible(backup_download_path(scope, code, target_drive))
    except OSError:
        return False


def backup_download_path(scope, code, target_drive):
    drive = "SERVER" if target_drive.strip().upper() == "SERVER" else target_drive
    mounted = _require_mounted_drive(drive)
    return _expected_backup_zip(scope, mounted["letter"], code)


def copy_file(file_path, scope=None, code=None):
    if archive.server_backup_mode():
        raise ValueError("Use Download ZIP for server backups.")
    if os.name != "nt":
        raise ValueError("Copying files to the Windows clipboard requires Windows.")
    norm_path = os.path.normpath(file_path)
    supplied = Path(norm_path)
    if not supplied.is_absolute() or not supplied.drive:
        raise ValueError("Provide an absolute Windows backup file path")
    mounted = _require_mounted_drive(supplied.drive)

    if scope is None:
        all_zip = archive.all_backup_path(mounted["letter"])
        if supplied == all_zip:
            scope = "all_data"
        elif code:
            scope = "current_book"
        else:
            raise ValueError("Invalid backup file path")

    expected_zip = _expected_backup_zip(scope, mounted["letter"], code)
    if supplied != expected_zip:
        raise ValueError("File path does not match the configured backup archive")
    if not os.path.isfile(norm_path):
        raise FileNotFoundError("Backup ZIP file was not found on disk. Create a backup first.")

    env = os.environ.copy()
    env["EMEDIC_CLIP_PATH"] = norm_path
    completed = subprocess.run(
        [
            "powershell",
            "-Sta",
            "-NoProfile",
            "-Command",
            (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$c = New-Object System.Collections.Specialized.StringCollection; "
                "[void]$c.Add($env:EMEDIC_CLIP_PATH); "
                "[System.Windows.Forms.Clipboard]::SetFileDropList($c)"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "Clipboard copy failed").strip()
        raise OSError(f"Failed to copy file to Windows clipboard: {detail}")
    return {"copied": True, "path": norm_path}
