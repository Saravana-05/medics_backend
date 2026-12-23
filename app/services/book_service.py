from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import re
import shutil
from app.core.local_libsql import DatabaseError, IntegrityError
from threading import Condition, RLock
from uuid import uuid4

from app.core.config import DATA_DIR, IS_FROZEN, PROFILE_DB, PROFILE_MIRROR_DB, TEMPLATE_DB
from app.core.local_libsql import connect as connect_libsql


BOOK_FIELDS = "id, company_name, financial_year, short_code, book_code, database_path"
BOOK_COLUMNS = f"{BOOK_FIELDS}, created_at, is_deleted"
BOOK_CODE = re.compile(r"[0-9]{2}-[0-9]{2}-[0-9]{3,}")
_active_lock = RLock()
_connection_idle = Condition(_active_lock)
_book_connections = {}
_active_code = None


def _copy_profile_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as temp:
        staged = Path(temp) / target.name
        shutil.copy2(source, staged)
        staged.replace(target)


def ensure_profile_db():
    if PROFILE_DB.is_file():
        return
    with _active_lock:
        if not PROFILE_DB.is_file():
            if not PROFILE_MIRROR_DB.is_file():
                raise FileNotFoundError("Profile.db and its DataPro.db mirror are missing")
            _copy_profile_file(PROFILE_MIRROR_DB, PROFILE_DB)


def sync_profile_mirror():
    with _active_lock, TemporaryDirectory() as temp:
        snapshot = Path(temp) / PROFILE_DB.name
        # Snapshot committed rows, including any SQLite WAL, then close before copying.
        snapshot_database(PROFILE_DB, snapshot)
        _copy_profile_file(snapshot, PROFILE_MIRROR_DB)


def connect_existing(path, mode="rw", *, check_same_thread=True):
    if Path(path) == PROFILE_DB:
        ensure_profile_db()
    return connect_libsql(path, mode, check_same_thread=check_same_thread)


def snapshot_database(source, destination):
    # VACUUM INTO snapshots committed data into a separate SQLite-compatible file.
    # libSQL requires query_only to be off to write that destination.
    with closing(connect_existing(source)) as connection:
        connection.execute("VACUUM INTO ?", (str(Path(destination).absolute()),))


def ensure_profile_schema():
    with _active_lock:
        ensure_profile_db()
        with closing(connect_existing(PROFILE_DB)) as connection, connection:
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(books)")}
            changed = "is_deleted" not in columns
            if changed:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute("ALTER TABLE books ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0")
                if "hidden" in columns:
                    connection.execute("UPDATE books SET is_deleted = 1 WHERE hidden = 1")
        if changed or not PROFILE_MIRROR_DB.is_file():
            sync_profile_mirror()


def _normalize_company_code(short_code):
    if not re.fullmatch(r"[0-9]+", short_code) or not short_code.strip("0"):
        raise ValueError("Company code must be a positive number")
    return short_code.lstrip("0").zfill(3)


def _year_prefix(financial_year):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{4}", financial_year):
        raise ValueError("Financial year must be in YYYY-YYYY format")
    start_year, end_year = financial_year.split("-")
    if not int(start_year) or int(end_year) != int(start_year) + 1:
        raise ValueError("Enter consecutive years for the financial year")
    return f"{start_year[-2:]}-{end_year[-2:]}"


def generate_book_code(financial_year, short_code=None, *, connection=None):
    financial_year = financial_year.strip()
    prefix = _year_prefix(financial_year)
    if short_code is not None:
        return f"{prefix}-{_normalize_company_code(short_code.strip())}"
    if connection is None:
        with closing(connect_existing(PROFILE_DB, "ro")) as registry:
            return generate_book_code(financial_year, connection=registry)
    registered = set()
    reserved_codes = set()
    highest = 0
    for book in connection.execute("SELECT book_code, financial_year, short_code FROM books"):
        code, year = book["book_code"], book["financial_year"]
        registered.add(code)
        reserved_codes.update(_registered_company_codes(book))
        if year == financial_year and BOOK_CODE.fullmatch(code):
            highest = max(highest, int(code.rsplit("-", 1)[1]))
    number = highest + 1
    while True:
        code = f"{prefix}-{number:03d}"
        folder = DATA_DIR / code
        if f"{number:03d}" not in reserved_codes and code not in registered and not (folder.exists() or folder.is_symlink()):
            return code
        number += 1


def _registered_company_codes(book):
    codes = set()
    for value in (book["short_code"], book["book_code"].rsplit("-", 1)[-1]):
        try:
            codes.add(_normalize_company_code((value or "").strip()))
        except ValueError:
            continue
    return codes


def company_code_conflicts(connection, company_name, company_code, book_code):
    incoming = _registered_company_codes({"short_code": company_code, "book_code": book_code})
    name = " ".join(company_name.split()).casefold()
    return any(
        " ".join(book["company_name"].split()).casefold() != name
        and incoming.intersection(_registered_company_codes(book))
        for book in connection.execute("SELECT company_name, short_code, book_code FROM books")
    )


def _verify_company_code(connection, company_name, company_code):
    # Older books can have a nonnumeric short code. Their suffix identifies the company.
    name = " ".join(company_name.split()).casefold()
    for book in connection.execute("SELECT company_name, short_code, book_code FROM books"):
        registered_name = " ".join(book["company_name"].split()).casefold()
        try:
            registered_code = _normalize_company_code(book["short_code"].strip())
        except ValueError:
            registered_code = book["book_code"].rsplit("-", 1)[-1]
        if company_code in _registered_company_codes(book) and registered_name != name:
            raise FileExistsError(f"Company code {company_code} belongs to {book['company_name']}")
        if registered_name == name and registered_code != company_code:
            raise FileExistsError(f"{book['company_name']} uses company code {registered_code}")


def create_book_schema(database_path):
    with closing(connect_existing(TEMPLATE_DB, "ro")) as template:
        definitions = template.execute(
            "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL AND name NOT GLOB 'sqlite_*' "
            "ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 WHEN 'view' THEN 2 ELSE 3 END, rowid"
        ).fetchall()

    database_path.touch(exist_ok=False)
    with closing(connect_existing(database_path)) as company, company:
        company.execute("BEGIN IMMEDIATE")
        for definition in definitions:
            company.execute(definition[0])


def create_book(financial_year, company_name, short_code=None, start_date=None, *, settings=None):
    financial_year = financial_year.strip()
    company_name = company_name.strip()
    prefix = _year_prefix(financial_year)
    today = date.today()
    current_year = today.year - (today.month < 4)
    if int(financial_year[:4]) < current_year or (
        settings and settings.get("from_date") and date.fromisoformat(settings["from_date"]) < date(current_year, 4, 1)
    ):
        raise ValueError("A new book cannot be created for a previous financial period")
    if not company_name or len(company_name) > 50:
        raise ValueError("Business Name is required and must be 50 characters or fewer")
    if start_date is None:
        start_date = f"{financial_year[:4]}-04-01"
    try:
        if date.fromisoformat(start_date).isoformat() != start_date:
            raise ValueError
    except ValueError as error:
        raise ValueError("Start date must be in YYYY-MM-DD format") from error
    if not TEMPLATE_DB.is_file():
        raise FileNotFoundError("Template database not found")

    ensure_profile_schema()
    book_folder = None
    with _active_lock:
        try:
            with closing(connect_existing(PROFILE_DB)) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                normalized_name = " ".join(company_name.split()).casefold()
                existing_years = [
                    row["financial_year"] for row in connection.execute(
                        "SELECT company_name, financial_year FROM books"
                    ) if " ".join(row["company_name"].split()).casefold() == normalized_name
                ]
                if financial_year in existing_years:
                    raise FileExistsError("This hospital already has a book for the selected financial period")
                if any(year > financial_year for year in existing_years):
                    raise ValueError("A new book cannot be created before this hospital's latest financial period")
                if short_code and short_code.strip():
                    short_code = _normalize_company_code(short_code.strip())
                    _verify_company_code(connection, company_name, short_code)
                    code = f"{prefix}-{short_code}"
                else:
                    code = generate_book_code(financial_year, connection=connection)
                    short_code = code.rsplit("-", 1)[-1]
                if connection.execute("SELECT 1 FROM books WHERE book_code = ?", (code,)).fetchone():
                    raise FileExistsError(f"Book {code} already exists")
                folder = DATA_DIR / code
                folder.mkdir(parents=True, exist_ok=False)
                book_folder = folder
                database_path = folder / f"{code}.db"
                create_book_schema(database_path)
                values = (company_name, financial_year, short_code, code)
                with closing(connect_existing(database_path)) as company, company:
                    columns = {row["name"] for row in company.execute("PRAGMA table_info(company_info)")}
                    if "start_date" not in columns:
                        company.execute("ALTER TABLE company_info ADD COLUMN start_date TEXT")
                    company.execute(
                        "INSERT INTO company_info (company_name, financial_year, short_code, book_code, start_date) "
                        "VALUES (?, ?, ?, ?, ?)", (*values, start_date)
                    )
                    if settings is not None:
                        company.execute("CREATE TABLE IF NOT EXISTS book_settings (id INTEGER PRIMARY KEY, settings TEXT NOT NULL)")
                        company.execute("INSERT INTO book_settings VALUES (1, ?)", (json.dumps(settings),))
                cursor = connection.execute(
                    "INSERT INTO books (company_name, financial_year, short_code, book_code, database_path, is_deleted) "
                    "VALUES (?, ?, ?, ?, ?, 0)", (*values, str(database_path))
                )
                book = connection.execute(
                    f"SELECT {BOOK_FIELDS} FROM books WHERE id = ?", (cursor.lastrowid,)
                ).fetchone()
        except Exception:
            if book_folder is not None:
                shutil.rmtree(book_folder, ignore_errors=True)
            raise
        sync_profile_mirror()
    return {"message": "Hospital created successfully", **dict(book), "start_date": start_date}


def list_books(include_deleted=False):
    ensure_profile_schema()
    with closing(connect_existing(PROFILE_DB, "ro")) as connection:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(books)")}
        condition = "" if include_deleted else "WHERE is_deleted = 0"
        if condition and "is_hidden" in columns:
            condition += " AND is_hidden = 0"
        return [dict(row) for row in connection.execute(
            f"SELECT {BOOK_COLUMNS} FROM books {condition} ORDER BY created_at DESC, id DESC"
        )]


def get_book(connection, book_code):
    book = connection.execute(
        f"SELECT {BOOK_COLUMNS} FROM books WHERE book_code = ? AND is_deleted = 0", (book_code,)
    ).fetchone()
    if book is None:
        raise LookupError("Book is unavailable")
    return dict(book)


def company_path(book):
    code = book["book_code"]
    if not BOOK_CODE.fullmatch(code):
        raise ValueError("Invalid book code")
    # Portable desktop copies can retain registry paths from the original drive.
    if not IS_FROZEN and book["database_path"]:
        stored = Path(book["database_path"])
        if stored.is_absolute() and stored.name.casefold() == f"{code}.db".casefold() and stored.is_file():
            return stored
    path = DATA_DIR / code / f"{code}.db"
    if path.is_file():
        return path
    raise FileNotFoundError("Book database file is unavailable")


def _connect_to_book(book_code, *, write=False, check_same_thread=True):
    ensure_profile_schema()
    with closing(connect_existing(PROFILE_DB, "ro")) as registry:
        book = get_book(registry, book_code)
    connection = connect_existing(
        company_path(book), "rw" if write else "ro", check_same_thread=check_same_thread
    )
    try:
        row = connection.execute("SELECT 1 FROM company_info WHERE book_code = ?", (book_code,)).fetchone()
        if row is None:
            raise ValueError("Company database does not match the selected book")
    except Exception:
        connection.close()
        raise
    return book, connection


@contextmanager
def company_connection(book_code, *, write=False, check_same_thread=True):
    with _active_lock:
        book, connection = _connect_to_book(book_code, write=write, check_same_thread=check_same_thread)
        _book_connections[book_code] = _book_connections.get(book_code, 0) + 1
    try:
        with closing(connection), connection:
            yield book, connection
    finally:
        with _connection_idle:
            _book_connections[book_code] -= 1
            if not _book_connections[book_code]:
                del _book_connections[book_code]
                _connection_idle.notify_all()


def wait_for_book_connections(book_code, timeout=5):
    with _connection_idle:
        if not _connection_idle.wait_for(lambda: book_code not in _book_connections, timeout=timeout):
            raise OSError("The book database is busy. Try again when the current operation finishes.")


def wait_for_all_book_connections(timeout=1):
    with _connection_idle:
        if not _connection_idle.wait_for(lambda: not _book_connections, timeout=timeout):
            raise OSError("A book database operation is currently in progress. Try again when it finishes.")


def get_active_db_connection(book_code=None):
    """Return the selected book connection. The caller must close it."""
    _, connection = _connect_to_book(resolve_active_code(book_code), write=True, check_same_thread=False)
    return connection


def resolve_active_code(book_code=None):
    with _active_lock:
        code = _active_code if book_code is None else book_code
        if not code:
            raise LookupError("No book is open")
        return code


def open_book(book_code, *, remember=True):
    global _active_code
    with _active_lock, company_connection(book_code) as (book, _):
        if remember:
            _active_code = book_code
        return {key: book[key] for key in ("book_code", "company_name", "financial_year", "short_code")}


def get_active_book(book_code=None):
    with _active_lock:
        try:
            return open_book(resolve_active_code(book_code), remember=False)
        except (LookupError, FileNotFoundError, ValueError, DatabaseError):
            if book_code is None:
                close_book()
            return None


def close_book(book_code=None):
    global _active_code
    with _active_lock:
        if book_code is None or _active_code == book_code:
            _active_code = None


def delete_book(book_code, hard_delete=False, *, remove_data=False):
    if not BOOK_CODE.fullmatch(book_code):
        raise LookupError("Book is unavailable")
    ensure_profile_schema()
    with _active_lock:
        if hard_delete or remove_data:
            wait_for_book_connections(book_code)
        folder = DATA_DIR / book_code
        pending = None
        try:
            with closing(connect_existing(PROFILE_DB)) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                if hard_delete:
                    result = connection.execute("DELETE FROM books WHERE book_code = ?", (book_code,))
                else:
                    result = connection.execute(
                        "UPDATE books SET is_deleted = 1 WHERE book_code = ?", (book_code,)
                    )
                if not result.rowcount:
                    raise LookupError("Book is unavailable")
                if (hard_delete or remove_data) and (folder.exists() or folder.is_symlink()):
                    if folder.resolve() != DATA_DIR.resolve() / book_code or not folder.is_dir():
                        raise ValueError("Book folder is outside the data directory or is not a directory")
                    pending = DATA_DIR / f".deleted-{book_code}-{uuid4().hex}"
                    folder.rename(pending)
        except Exception:
            if pending is not None and pending.exists():
                pending.rename(folder)
            raise
        if _active_code == book_code:
            close_book()
        if pending is not None:
            shutil.rmtree(pending)
        sync_profile_mirror()


def safe_delete_record(db_path, table_name, record_id):
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", table_name):
        raise ValueError("Invalid table name")
    with closing(connect_existing(db_path)) as connection:
        try:
            with connection:
                result = connection.execute(f'DELETE FROM "{table_name}" WHERE id = ?', (record_id,))
            return bool(result.rowcount)
        except IntegrityError as error:
            raise ValueError("Cannot delete: record is referenced by other data") from error

def book_edit_details(book_code):
    with company_connection(book_code) as (book, db):
        return _book_edit_details(book, db)


def _book_edit_details(book, db):
    row = db.execute("SELECT * FROM company_info WHERE book_code=?", (book["book_code"],)).fetchone()
    tables = {item[0] for item in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    settings = {}
    if "book_settings" in tables:
        setting = db.execute("SELECT settings FROM book_settings WHERE id=1").fetchone()
        settings = json.loads(setting[0]) if setting else {}
    year = int(book["financial_year"][:4])
    transacted = any(db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone() is not None
                     for table in ("op_appointment_bookings", "op_preliminary_checkups", "emedix_desk_patients", "appointment")
                     if table in tables)
    # START: MODIFY_BOOK_SETTINGS_REMOVABLE
    transacted = transacted or bool(settings.get("modify_book_test_transaction"))
    # END: MODIFY_BOOK_SETTINGS_REMOVABLE
    return {"book_code": book["book_code"], "company_name": book["company_name"],
            "financial_year": book["financial_year"], "from_date": f"{year}-04-01",
            "to_date": f"{year + 1}-03-31", "start_date": row.get("start_date") or settings.get("start_date") or f"{year}-04-01",
            "transacted": transacted}


def modify_book(book_code, company_name, start_date):
    company_name = company_name.strip()
    if not company_name or len(company_name) > 50:
        raise ValueError("Business Name is required and must be 50 characters or fewer")
    with _active_lock:
        with closing(connect_existing(PROFILE_DB)) as registry, registry:
            registry.execute("BEGIN IMMEDIATE")
            with company_connection(book_code, write=True) as (book, db):
                db.execute("BEGIN IMMEDIATE")
                before = _book_edit_details(book, db)
                if not before["from_date"] <= start_date <= before["to_date"]:
                    raise ValueError("Start Date must be within the financial year")
                if before["transacted"] and start_date != before["start_date"]:
                    raise ValueError("Start Date cannot be changed when transactions exist")
                normalized = " ".join(company_name.split()).casefold()
                if normalized != " ".join(book["company_name"].split()).casefold():
                    for other in registry.execute("SELECT company_name, book_code FROM books"):
                        if other["book_code"] != book_code and " ".join(other["company_name"].split()).casefold() == normalized:
                            raise FileExistsError("This hospital already has a book with the selected Business Name")
                columns = {row["name"] for row in db.execute("PRAGMA table_info(company_info)")}
                if "start_date" not in columns:
                    db.execute("ALTER TABLE company_info ADD COLUMN start_date TEXT")
                db.execute("UPDATE company_info SET company_name=?, start_date=? WHERE book_code=?",
                           (company_name, start_date, book_code))
                if "current_date" in columns and start_date != before["start_date"]:
                    db.execute("UPDATE company_info SET current_date=? WHERE book_code=? AND current_date=?",
                               (start_date, book_code, before["start_date"]))
                if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='book_settings'").fetchone():
                    row = db.execute("SELECT settings FROM book_settings WHERE id=1").fetchone()
                    if row:
                        settings = json.loads(row[0])
                        settings["start_date"] = start_date
                        db.execute("UPDATE book_settings SET settings=? WHERE id=1", (json.dumps(settings),))
                registry.execute("UPDATE books SET company_name=? WHERE book_code=?", (company_name, book_code))
        sync_profile_mirror()
    return book_edit_details(book_code)


# START: MODIFY_BOOK_SETTINGS_REMOVABLE
def set_modify_book_transaction(book_code, transacted):
    with _active_lock, company_connection(book_code, write=True) as (book, db):
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS book_settings (id INTEGER PRIMARY KEY, settings TEXT NOT NULL)")
        row = db.execute("SELECT settings FROM book_settings WHERE id=1").fetchone()
        settings = json.loads(row[0]) if row else {}
        if transacted:
            settings["modify_book_test_transaction"] = True
        else:
            settings.pop("modify_book_test_transaction", None)
        db.execute("INSERT INTO book_settings (id, settings) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET settings=excluded.settings",
                   (json.dumps(settings),))
        return _book_edit_details(book, db)
# END: MODIFY_BOOK_SETTINGS_REMOVABLE
