"""Authenticated restore discovery and execution."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import ctypes
from ctypes import wintypes
import gc
import logging
import os
import secrets
import subprocess
from tempfile import TemporaryDirectory
from hashlib import sha256
from time import monotonic, sleep, time
from typing import Literal
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.local_libsql import DatabaseError
from app.services import book_archive as archive, book_service as books, file_management as files

router = APIRouter(prefix="/api/v1/books/restore")
logger = logging.getLogger(__name__)
Mode = Literal["all", "year"]
CHANGED = "The backup file has changed or is unavailable. Select a live backup after scanning."
WRONG_MODE = "This filename does not match the selected backup mode. Select the appropriate tab."
EXISTS = "Book already exists in the system. Creation restore cannot overwrite it."
SESSION_PREFIX = "restore_session:"
SESSION_EXPIRED = "Session expired — please validate Super Password again"


class Password(BaseModel):
    password: str = Field(max_length=10)


@router.post("/authorize")
def authorize(request: Password):
    configured = files.metadata("super_password") or ""
    if not secrets.compare_digest((configured if configured.strip() else "").encode(), request.password.encode()):
        raise HTTPException(403, "Invalid Super Password. Please try again.")
    token = secrets.token_urlsafe(32)
    now = int(time())
    # Store only a digest so every worker can verify the same session.
    with closing(books.connect_existing(books.PROFILE_DB)) as db, db:
        db.execute("DELETE FROM app_meta WHERE key GLOB ? AND CAST(value AS INTEGER) <= ?",
                   (SESSION_PREFIX + "*", now))
        db.execute("INSERT INTO app_meta (key, value) VALUES (?, ?)",
                   (session_key(token), str(now + 1800)))
    return {"token": token}


def session_key(token):
    return SESSION_PREFIX + sha256(token.encode()).hexdigest()


def authorized(x_restore_token: str = Header(default="")):
    expires = files.metadata(session_key(x_restore_token)) if x_restore_token else None
    if not expires or int(expires) <= time():
        raise HTTPException(403, SESSION_EXPIRED)


guard = [Depends(authorized)]


def active_code(code, header):
    if not code or code != header or not books.BOOK_CODE.fullmatch(code):
        raise HTTPException(409, "Open the book before restoring it.")
    return code


def call(action, *args):
    try:
        return action(*args)
    except FileNotFoundError as error:
        raise HTTPException(404, str(error)) from error
    except (BadZipFile, KeyError, ValueError) as error:
        raise HTTPException(400, str(error)) from error
    except (DatabaseError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise HTTPException(409, str(error)) from error


def archive_paths(drive, mode, code=None):
    if drive != "SERVER" and archive.server_backup_mode():
        raise ValueError("Select Server Storage.")
    if drive != "SERVER" and (not drive.strip().rstrip(":").isalpha() or len(drive.strip().rstrip(":")) != 1):
        raise ValueError("Select a valid drive.")
    source = ("SERVER" if drive == "SERVER" else archive.source_drive()) if code is None else None
    for found_code, path in archive._backup_files(drive, "all" if mode == "all" else "local"):
        if source is not None:
            expected_folder = ("AllBack" if mode == "all" else found_code) + source
            if path.parent.name.casefold() != expected_folder.casefold():
                continue
        if mode == "all":
            suffix = "SERVER" if path.parent.name.casefold() == "allbackserver" else path.parent.name[-1:].upper()
            if path.parent.name.casefold() != ("AllBack" + suffix).casefold() or path.name.casefold() != ("All" + suffix + ".zip").casefold():
                continue
        elif (code and found_code != code) or path.stem.casefold() != path.parent.name.casefold():
            continue
        yield path


def backup_stamp(path, expected=None):
    if not path.is_file():
        raise FileNotFoundError(CHANGED)
    info = path.stat()
    if expected is not None and not abs(info.st_mtime - expected) <= 2:
        raise FileNotFoundError(CHANGED)
    return info


def period(row):
    return " ".join(row["company_name"].split()).casefold(), row["financial_year"]


def exists(registry, row):
    return (books.DATA_DIR / row["book_code"]).exists() or any(
        existing["book_code"] == row["book_code"] or period(existing) == period(row)
        for existing in registry.execute("SELECT book_code, company_name, financial_year FROM books WHERE is_deleted = 0")
    )


def valid_database(path, code):
    with path.open("rb") as handle:
        if handle.read(16) != b"SQLite format 3\x00":
            raise ValueError("Backup has an invalid database header.")
    return archive._company_metadata(path, code)


def check_mode(source, mode):
    if ("Profile.db" in source.namelist()) != (mode == "all"):
        raise ValueError(WRONG_MODE)
    archive._verified_zip(source)


def profile_rows(source, stage):
    profile = stage / "Profile.db"
    archive._copy_member(source, "Profile.db", profile)
    with closing(books.connect_existing(profile, "ro")) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Backup Profile.db failed verification.")
        return [dict(row) for row in db.execute("SELECT * FROM books")]


def inspect_archive(path, mode, required_code=None, drive=None):
    path = Path(path)
    if not path.is_absolute() or path.suffix.casefold() != ".zip":
        raise ValueError("Select an E-medix ZIP backup.")
    stamp = backup_stamp(path)
    with ZipFile(path) as source, TemporaryDirectory() as tmp:
        check_mode(source, mode)
        stage = Path(tmp)
        if mode == "all":
            rows = [row for row in profile_rows(source, stage) if books.BOOK_CODE.fullmatch(row["book_code"])
                    and f'Data/{row["book_code"]}/{row["book_code"]}.db' in source.namelist()]
        else:
            codes = [name[:-3] for name in source.namelist() if name.endswith(".db") and books.BOOK_CODE.fullmatch(name[:-3])]
            if len(codes) != 1 or (required_code and codes[0] != required_code):
                raise ValueError("ZIP does not contain the expected E-medix book database.")
            member = archive._zip_members(source, codes[0])
            archive._copy_member(source, member, stage / member)
            rows = [valid_database(stage / member, codes[0])]
        if not rows:
            raise ValueError("No E-medix book records were found in the backup.")
    if backup_stamp(path).st_mtime_ns != stamp.st_mtime_ns:
        raise FileNotFoundError(CHANGED)
    with closing(books.connect_existing(books.PROFILE_DB, "ro")) as registry:
        return [{"drive": drive or ("SERVER" if archive.server_backup_mode() else path.drive.rstrip(":").upper()), "folder_path": str(path.parent),
                 "file_name": path.name, "full_path": str(path), "mtime": stamp.st_mtime,
                 "modified_at": datetime.fromtimestamp(stamp.st_mtime).astimezone().isoformat(),
                 "status": "Last & Live", "exists_live": exists(registry, row),
                 **{key: row[key] for key in ("book_code", "company_name", "financial_year")}}
                for row in rows]


def scan_drive(drive, mode, code=None):
    records, errors = [], []
    preferred = archive.all_backup_path(drive) if mode == "all" else (
        archive.archive_path(code, drive) if code else None
    )
    for path in sorted(archive_paths(drive, mode, code), key=lambda item: (item != preferred, str(item).casefold())):
        try:
            records.extend(inspect_archive(path, mode, code, drive))
        except (OSError, ValueError, BadZipFile, DatabaseError, KeyError, RuntimeError) as error:
            errors.append(f"{path.name}: {error}")
    return records, errors


class Scan(BaseModel):
    drive: str
    mode: Mode


class Inspect(BaseModel):
    zip_path: str
    mode: Mode


@router.post("/scan-create", dependencies=guard)
def scan_create(request: Scan):
    if request.drive == "ALL":
        records, errors = [], []
        locations = call(files.list_mounted_drives)
        for drive in locations["drives"]:
            if drive["letter"] == "SERVER" and locations["source_drive"] != "SERVER":
                continue
            try:
                found, failures = scan_drive(drive["letter"], request.mode)
            except (OSError, ValueError):
                continue
            records.extend(found)
            errors.extend(failures)
    else:
        call(files._require_mounted_drive, request.drive)
        records, errors = call(scan_drive, request.drive, request.mode)
    records.sort(key=lambda row: row["financial_year"], reverse=True)
    records.sort(key=lambda row: row["company_name"].casefold())
    return {"records": records, "errors": errors}


@router.post("/inspect-zip", dependencies=guard)
def inspect_zip(request: Inspect):
    return {"records": call(inspect_archive, request.zip_path, request.mode), "errors": []}


@router.post("/browse-zip", dependencies=guard)
def browse_zip():
    script = """
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$owner = New-Object Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$owner.Show()
$owner.Activate()
$dialog = New-Object Windows.Forms.OpenFileDialog
$dialog.Filter = 'ZIP backup (*.zip)|*.zip'
$dialog.CheckFileExists = $true
try { if ($dialog.ShowDialog($owner) -eq [Windows.Forms.DialogResult]::OK) { $dialog.FileName } }
finally { $dialog.Dispose(); $owner.Dispose() }
"""
    if os.name != "nt":
        raise HTTPException(400, "The native backup picker requires Windows.")
    result = call(lambda: subprocess.run(
        ["powershell.exe", "-NoProfile", "-Sta", "-Command", script], capture_output=True,
        encoding="utf-8", check=True, creationflags=subprocess.CREATE_NO_WINDOW,
    ))
    return {"path": result.stdout.strip() or None}


@router.get("/current-year/scan", dependencies=guard)
def scan_current(book_code: str, x_book_code: str = Header(default="")):
    code = active_code(book_code, x_book_code)
    drives = files.list_mounted_drives()["drives"]
    records, errors = [], []
    for drive in drives:
        try:
            found, failures = scan_drive(drive["letter"], "year", code)
            records.extend(found)
            errors.extend(failures)
        except (OSError, ValueError) as error:
            errors.append(str(error))
    return {"drives": drives, "records": sorted(records, key=lambda row: row["mtime"], reverse=True), "errors": errors}


def check_replace_access(path):
    """Windows replacement needs delete access even when SQL write probes succeed."""
    if os.name != "nt":
        return
    gc.collect()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create_file.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL
    handle = create_file(str(path), 0x00010000, 0x00000007, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        raise PermissionError(
            f"Windows cannot replace {path.name} (error {error}). "
            "Close any program holding the database open and check folder write permissions, then click Refresh."
        )
    close_handle(handle)


def replace_restore_file(source, destination):
    deadline = monotonic() + 2
    while True:
        try:
            gc.collect()
            os.replace(source, destination)
            return
        except OSError as error:
            if os.name != "nt" or getattr(error, "winerror", None) not in (5, 32, 33):
                raise
            if monotonic() >= deadline:
                raise PermissionError(
                    f"Windows cannot replace {destination.name}. "
                    "Close any program holding the database open and check folder write permissions, then click Refresh."
                ) from error
            sleep(0.1)


@router.get("/status", dependencies=guard)
def restore_status(book_code: str | None = None, x_book_code: str = Header(default="")):
    if book_code is not None:
        active_code(book_code, x_book_code)
    with books._active_lock:
        try:
            target = books.PROFILE_DB
            if book_code:
                books.wait_for_book_connections(book_code, timeout=0.5)
                with closing(books.connect_existing(books.PROFILE_DB, "ro")) as registry:
                    target = books.company_path(books.get_book(registry, book_code))
            files._check_db_ready(target)
            if book_code:
                archive._prepare_database_replacement(target)
                check_replace_access(target)
        except (OSError, ValueError, DatabaseError) as error:
            return {**files.data_status(False), "message": str(error)}
    return {**files.data_status(True), "message": "Software Location & Data Status verified."}


class CurrentSource(BaseModel):
    book_code: str
    full_path: str
    expected_mtime: float
    restore_user: Literal["Admin"] = "Admin"


def verified_path(request):
    path = Path(request.full_path)
    if not path.is_absolute():
        raise FileNotFoundError(CHANGED)
    server_path = archive.archive_path(request.book_code, "SERVER")
    drive = "SERVER" if path == server_path else path.drive
    if path not in archive_paths(drive, "year", request.book_code):
        raise FileNotFoundError(CHANGED)
    return path, backup_stamp(path, request.expected_mtime)


@router.post("/current-year/verify", dependencies=guard)
def verify_current(request: CurrentSource, x_book_code: str = Header(default="")):
    active_code(request.book_code, x_book_code)
    call(verified_path, request)
    return {"valid": True}


class Folder(BaseModel):
    book_code: str
    drive: str
    folder_path: str


@router.post("/current-year/open-folder", dependencies=guard)
def open_current_folder(request: Folder, x_book_code: str = Header(default="")):
    code = active_code(request.book_code, x_book_code)
    folder = Path(request.folder_path)
    default = call(archive.archive_path, code, request.drive).parent
    if folder != default and not any(path.parent == folder for path in archive_paths(request.drive, "year", code)):
        raise HTTPException(400, "Select the active book backup folder.")
    if not folder.is_dir() or folder.resolve() != folder:
        raise HTTPException(404, "The backup folder is unavailable.")
    if request.drive != "SERVER":
        call(files._open_explorer_foreground, str(folder))
    return {"path": str(folder)}


class CreateRestore(Inspect):
    book_code: str
    business_name: str
    financial_period: str
    expected_mtime: float


def same_file(path, stamp):
    current = backup_stamp(path)
    if (current.st_mtime_ns, current.st_size) != (stamp.st_mtime_ns, stamp.st_size):
        raise FileNotFoundError(CHANGED)


def record_restore(code, book, backup):
    try:
        folder = books.DATA_DIR.resolve() / code
        if folder.resolve() != folder:
            return
        note = folder / "ReadMe.txt"
        if note.is_symlink() or note.resolve() != note:
            return
        if note.is_file():
            with note.open(encoding="utf-8", newline="") as existing:
                lines = [line for line in existing if not line.startswith(
                    ("Restored Date & Time:", "Source backup ZIP:")
                )]
        else:
            lines = [f"Book Code: {code}\n", f"Company Name: {book['company_name']}\n",
                     f"Financial Year: {book['financial_year']}\n", "\n"]
        restored_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with TemporaryDirectory(dir=folder, prefix=".restore-note-") as tmp:
            staged = Path(tmp) / note.name
            with staged.open("w", encoding="utf-8", newline="") as output:
                output.writelines(lines)
                if lines and not lines[-1].endswith(("\r", "\n")):
                    output.write("\n")
                output.write(f"Restored Date & Time: {restored_at}\nSource backup ZIP: {backup}\n")
            os.replace(staged, note)
    except (OSError, UnicodeError):
        logger.warning("Could not update the restore ReadMe for %s", code)


def update_deleted_book(registry, code, values):
    assignments = ", ".join('"' + key.replace('"', '""') + '"=?' for key in values)
    registry.execute("UPDATE books SET " + assignments + " WHERE book_code=?", (*values.values(), code))


def create_from_backup(request):
    code = request.book_code
    path = Path(request.zip_path)
    if not books.BOOK_CODE.fullmatch(code) or not path.is_absolute() or path.suffix.lower() != ".zip":
        raise ValueError("Select a valid backup book.")
    selection = {"book_code": code, "company_name": request.business_name, "financial_year": request.financial_period}
    stamp = backup_stamp(path, request.expected_mtime)
    with books._active_lock, TemporaryDirectory(dir=books.DATA_DIR, prefix=".restore-create-") as tmp:
        stage = Path(tmp)
        payload = stage / "book"
        payload.mkdir()
        files._check_db_ready(books.PROFILE_DB)
        with ZipFile(path) as source:
            check_mode(source, request.mode)
            database = archive._extract_selected_book(source, code, "all" if request.mode == "all" else "local", payload)
            metadata = valid_database(database, code)
            if request.mode == "all":
                saved = next((row for row in profile_rows(source, stage) if row["book_code"] == code), None)
                if saved is None or period(saved) != period(selection):
                    raise ValueError("The backup registry does not match the selected book.")
                metadata = {**saved, **metadata}
            else:
                with closing(books.connect_existing(database, "ro")) as company:
                    metadata = {**dict(company.execute("SELECT * FROM company_info").fetchone()), **metadata}
        if period(metadata) != period(selection):
            raise ValueError("The archive does not match the selected business and period.")
        same_file(path, stamp)
        target = books.DATA_DIR / code
        destination = target / database.name
        published = committed = False
        deleted = None
        try:
            with closing(books.connect_existing(books.PROFILE_DB)) as registry, registry:
                registry.execute("BEGIN IMMEDIATE")
                if exists(registry, selection):
                    raise HTTPException(409, EXISTS)
                values = {**metadata, "database_path": str(destination), "is_deleted": 0}
                columns = [row["name"] for row in registry.execute("PRAGMA table_info(books)")
                           if row["name"] != "id" and row["name"] in values]
                deleted = registry.execute("SELECT * FROM books WHERE book_code=? AND is_deleted=1", (code,)).fetchone()
                payload.rename(target)
                published = True
                if deleted is not None:
                    update_deleted_book(registry, code, {key: values[key] for key in columns})
                else:
                    registry.execute(
                        "INSERT INTO books (" + ", ".join('"' + key.replace('"', '""') + '"' for key in columns)
                        + ") VALUES (" + ", ".join("?" for _ in columns) + ")",
                        tuple(values[key] for key in columns),
                    )
            committed = True
            books.sync_profile_mirror()
        except Exception:
            # Compensate only the row and directory created by this request.
            if committed:
                with closing(books.connect_existing(books.PROFILE_DB)) as registry, registry:
                    if deleted is not None:
                        update_deleted_book(registry, code, {key: deleted[key] for key in columns})
                    else:
                        registry.execute("DELETE FROM books WHERE book_code=? AND database_path=?", (code, str(destination)))
            if published:
                target.rename(payload)
            raise
        record_restore(code, metadata, path)
    return {"message": "1 Book Year created and restored.", "book_code": code}


@router.post("/create-book", dependencies=guard)
def create_book_from_backup(request: CreateRestore):
    return call(create_from_backup, request)


def replace_current(request):
    code = request.book_code
    path, stamp = verified_path(request)
    with books._active_lock:
        books.wait_for_book_connections(code, timeout=0.5)
        with closing(books.connect_existing(books.PROFILE_DB, "ro")) as registry:
            book = books.get_book(registry, code)
            live = books.company_path(book)
        expected_live = books.DATA_DIR.resolve() / code / f"{code}.db"
        if live.resolve() != expected_live:
            raise ValueError("Book database must be in its own Data folder.")
        with TemporaryDirectory(dir=live.parent, prefix=".restore-current-") as tmp:
            stage = Path(tmp)
            candidate = stage / live.name
            with ZipFile(path) as source:
                check_mode(source, "year")
                member = archive._zip_members(source, code)
                archive._copy_member(source, member, candidate)
            if period(valid_database(candidate, code)) != period(book):
                raise ValueError("Backup belongs to a different business or financial year.")
            same_file(path, stamp)
            files._check_db_ready(live)
            # The replacement check truncates WAL and rejects any remaining sidecars.
            # Keeping those files intact avoids disturbing an external live reader.
            archive._prepare_database_replacement(live)
            check_replace_access(live)
            rollback = live.with_name(live.name + ".restore_bak")
            if rollback.exists():
                raise FileExistsError("A previous restore rollback copy already exists.")
            staged_copy = stage / rollback.name
            books.snapshot_database(live, staged_copy)
            archive._prepare_database_replacement(live)
            check_replace_access(live)
            staged_copy.rename(rollback)
            replaced = False
            try:
                replace_restore_file(candidate, live)
                replaced = True
                valid_database(live, code)
            except BaseException:
                if replaced:
                    replace_restore_file(rollback, live)
                else:
                    rollback.unlink()
                raise
            rollback.unlink()
        record_restore(code, book, path)
    logger.info("Current-year restore completed for %s by %s", code, request.restore_user)
    return {"backup_datetime": datetime.fromtimestamp(stamp.st_mtime).astimezone().isoformat(),
            "restore_user": request.restore_user}


@router.post("/current-year/run", dependencies=guard)
def current_year_run(request: CurrentSource, x_book_code: str = Header(default="")):
    active_code(request.book_code, x_book_code)
    return call(replace_current, request)
