from contextlib import closing
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from app.core.config import BASE_DIR, DATA_DIR, PROFILE_DB
from app.services.book_service import (
    BOOK_CODE, _active_lock, _normalize_company_code, _verify_company_code, company_path,
    connect_existing, ensure_profile_schema, get_book, list_books, wait_for_book_connections,
)


def source_drive():
    drive = PureWindowsPath(str(BASE_DIR)).drive
    if not re.fullmatch(r"[A-Za-z]:", drive):
        raise ValueError("The project must be on a Windows drive to use drive-based backups")
    return drive[0].upper()


def backup_root(target_drive=None):
    drive = source_drive() if target_drive is None else target_drive.strip().rstrip("\\:").upper()
    if not re.fullmatch(r"[A-Z]", drive):
        raise ValueError("Enter a single target drive letter, such as D")
    mount = Path(f"{drive}:\\")
    if not mount.is_dir():
        raise FileNotFoundError(f"Drive {drive}: is unavailable")
    root = mount / "Trident" / "Skiode" / "Backup" / "E-medix"
    if root.resolve() != root:
        raise ValueError("The backup location must not point to another directory")
    return root


def archive_path(book_code, target_drive=None):
    if not BOOK_CODE.fullmatch(book_code):
        raise ValueError("Invalid book code")
    label = book_code + source_drive()
    path = backup_root(target_drive) / label / f"{label}.zip"
    if path.resolve() != path:
        raise ValueError("Invalid backup location")
    return path


def _zip_members(archive, book_code):
    seen = set()
    database = f"{book_code}.db"
    for member in archive.infolist():
        name = member.filename.rstrip("/")
        parts = name.split("/")
        if any(
            part in ("", ".", "..") or part.endswith((".", " "))
            or re.search(r'[<>:"\\|?*\x00-\x1f]', part) or PureWindowsPath(part).is_reserved()
            for part in parts
        ):
            raise ValueError("Backup contains an invalid file name")
        key = name.casefold()
        if key in seen:
            raise ValueError("Backup contains duplicate file names")
        if key in {database.casefold() + suffix for suffix in ("-wal", "-shm", "-journal")}:
            raise ValueError("Backup contains SQLite sidecar files")
        seen.add(key)
    if database not in archive.namelist() or archive.getinfo(database).is_dir():
        raise ValueError("Backup does not contain the expected book database")
    if archive.testzip() is not None:
        raise ValueError("Backup failed ZIP integrity verification")
    return database


def _company_metadata(path, book_code, *, verify_integrity=True):
    with closing(connect_existing(path, "ro")) as connection:
        if verify_integrity and connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Backup database failed SQLite integrity verification")
        rows = connection.execute(
            "SELECT company_name, financial_year, short_code, book_code FROM company_info"
        ).fetchall()
    if len(rows) != 1 or rows[0]["book_code"] != book_code:
        raise ValueError("Backup database does not match the selected book")
    return dict(rows[0])


def _backup_book(book, target_drive):
    code = book["book_code"]
    source = company_path(book)
    destination = archive_path(code, target_drive)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        staging = Path(temp)
        snapshot = staging / source.name
        with closing(connect_existing(source, "ro")) as connection:
            with closing(sqlite3.connect(snapshot)) as copy:
                connection.backup(copy)
        _company_metadata(snapshot, code)
        draft = staging / destination.name
        with ZipFile(draft, "w", ZIP_DEFLATED) as archive:
            archive.write(snapshot, f"{code}.db")
            folder = source.parent.resolve()
            for item in folder.rglob("*"):
                if item.resolve() != item:
                    raise ValueError("Book folder contains a link that cannot be backed up")
                relative = item.relative_to(folder)
                if relative.as_posix().casefold() in {
                    source.name.casefold() + suffix for suffix in ("", "-wal", "-shm", "-journal")
                }:
                    continue
                archive.write(item, relative.as_posix())
        with ZipFile(draft) as archive:
            _zip_members(archive, code)
        draft.replace(destination)
    return {"book_code": code, "backup_zip_path": str(destination)}


def backup_book(book_code, target_drive=None):
    with _active_lock, closing(connect_existing(PROFILE_DB, "ro")) as registry:
        return _backup_book(get_book(registry, book_code), target_drive)


def backup_all_books(target_drive=None):
    backup_root(target_drive)
    backups, failed = [], []
    with _active_lock:
        for book in list_books(include_deleted=True):
            try:
                backups.append(_backup_book(book, target_drive))
            except (OSError, ValueError, sqlite3.DatabaseError, BadZipFile) as error:
                failed.append({"book_code": book["book_code"], "detail": str(error)})
    return {"backups": backups, "failed": failed}


def _backup_files(target_drive):
    root = backup_root(target_drive)
    pattern = re.compile(r"([0-9]{2}-[0-9]{2}-[0-9]{3,})[A-Z]")
    for folder in sorted(root.glob("*")):
        match = pattern.fullmatch(folder.name)
        if not match or not folder.is_dir() or folder.resolve() != folder:
            continue
        path = folder / (folder.name + ".zip")
        if path.is_file() and path.resolve() == path:
            yield match[1], path


def list_backups(target_drive=None):
    backups = []
    for code, path in _backup_files(target_drive):
        backup = {"book_code": code, "backup_zip_path": str(path)}
        try:
            with TemporaryDirectory() as temp, ZipFile(path) as archive:
                database = Path(temp) / f"{code}.db"
                with archive.open(database.name) as member, database.open("wb") as copy:
                    shutil.copyfileobj(member, copy)
                metadata = _company_metadata(database, code, verify_integrity=False)
                backup.update(company_name=metadata["company_name"], financial_year=metadata["financial_year"])
        except (BadZipFile, KeyError, OSError, RuntimeError, ValueError, sqlite3.DatabaseError):
            # Keep the filename visible if this archive cannot provide a label.
            pass
        backups.append(backup)
    return backups


def restore_book(book_code, target_drive=None):
    with _active_lock, closing(connect_existing(PROFILE_DB, "ro")) as registry:
        book = get_book(registry, book_code)
        destination = DATA_DIR / book_code / f"{book_code}.db"
        if destination.resolve() != DATA_DIR.resolve() / book_code / destination.name:
            raise ValueError("Book database is outside the data directory")
        if not destination.is_file() or company_path(book).resolve() != destination.resolve():
            raise ValueError("The active book must be stored in its Data folder")
        wait_for_book_connections(book_code)
        with TemporaryDirectory(dir=destination.parent) as temp:
            with ZipFile(archive_path(book_code, target_drive)) as archive:
                member = _zip_members(archive, book_code)
                restored = Path(archive.extract(member, temp))
            metadata = _company_metadata(restored, book_code)
            for key in ("company_name", "financial_year", "short_code"):
                if metadata[key] != book[key]:
                    raise ValueError("Backup belongs to a different company or financial year")
            with closing(connect_existing(destination)) as connection:
                if connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                    raise ValueError("The current book database is busy")
            if any(Path(str(destination) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
                raise ValueError("The current book database has open SQLite files")
            restored.replace(destination)
    return metadata


def restore_create_book(backup_zip_path):
    supplied = Path(backup_zip_path)
    match = re.fullmatch(r"([0-9]{2}-[0-9]{2}-[0-9]{3,})[A-Z]", supplied.stem)
    if not match or not supplied.is_absolute() or supplied.suffix != ".zip":
        raise ValueError("Select a backup from the backup list")
    code = match[1]
    approved = {str(path) for _, path in _backup_files(PureWindowsPath(backup_zip_path).drive)}
    if str(supplied) not in approved:
        raise ValueError("Select a backup from the backup list")

    ensure_profile_schema()
    folder = DATA_DIR / code
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _active_lock, TemporaryDirectory(dir=DATA_DIR) as temp:
        stage = Path(temp) / code
        stage.mkdir()
        with ZipFile(supplied) as archive:
            member = _zip_members(archive, code)
            archive.extractall(stage)
        metadata = _company_metadata(stage / member, code)
        published = False
        try:
            with closing(connect_existing(PROFILE_DB)) as registry, registry:
                registry.execute("BEGIN IMMEDIATE")
                existing = registry.execute(
                    "SELECT company_name, is_deleted FROM books WHERE book_code = ?", (code,)
                ).fetchone()
                if folder.exists() or folder.is_symlink() or (existing and not existing["is_deleted"]):
                    raise FileExistsError("This book already exists. Use Restore Current Backup to overwrite it.")
                if existing and existing["company_name"] != metadata["company_name"]:
                    raise FileExistsError("This book code belongs to a different company")
                try:
                    company_code = _normalize_company_code(metadata["short_code"])
                except ValueError:
                    company_code = code.rsplit("-", 1)[-1]
                _verify_company_code(registry, metadata["company_name"], company_code)
                stage.rename(folder)
                published = True
                registry.execute(
                    "INSERT INTO books (company_name, financial_year, short_code, book_code, database_path, is_deleted) "
                    "VALUES (?, ?, ?, ?, ?, 0) ON CONFLICT(book_code) DO UPDATE SET "
                    "company_name=excluded.company_name, financial_year=excluded.financial_year, "
                    "short_code=excluded.short_code, database_path=excluded.database_path, is_deleted=0",
                    (*[metadata[key] for key in ("company_name", "financial_year", "short_code", "book_code")],
                     str(folder / member)),
                )
        except Exception:
            if published:
                folder.rename(stage)
            raise
    return metadata
