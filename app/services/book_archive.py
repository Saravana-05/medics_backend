from contextlib import closing
from datetime import datetime
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from uuid import uuid4
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from app.services.financial_period import period_record
from app.core.config import BASE_DIR, DATA_DIR, IS_FROZEN, PROFILE_DB, load_setting
from app.services.book_service import (
    BOOK_CODE, _active_lock, company_path, connect_existing, ensure_profile_schema,
    company_code_conflicts, generate_book_code, get_book, snapshot_database, sync_profile_mirror, wait_for_book_connections,
)


_inspected = {}
_inspected_lock = Lock()
_inspection_lifetime = 30 * 60


def server_backup_mode():
    return load_setting("APP_DEPLOYMENT_MODE", "local" if os.name == "nt" else "cloud").lower() in {"cloud", "server"}


def source_drive():
    if server_backup_mode():
        return "SERVER"
    drive = PureWindowsPath(str(BASE_DIR)).drive
    if not re.fullmatch(r"[A-Za-z]:", drive):
        raise ValueError("The project must be on a Windows drive to use drive-based backups")
    return drive[0].upper()


def backup_root(target_drive=None):
    if server_backup_mode():
        if target_drive not in (None, "", "SERVER"):
            raise ValueError("Select Server Storage for online backups")
        root = Path(load_setting("BACKUP_ROOT", str(BASE_DIR.parent / "Backup" / "E-medix")))
        if not root.is_absolute():
            raise ValueError("BACKUP_ROOT must be an absolute server path")
        return root.resolve()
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


def all_backup_path(target_drive=None):
    drive = source_drive()
    path = backup_root(target_drive) / f"AllBack{drive}" / f"All{drive}.zip"
    if path.resolve() != path:
        raise ValueError("Invalid backup location")
    return path


def _validate_member_name(name, database, seen):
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


def _zip_members(archive, book_code):
    seen = set()
    database = f"{book_code}.db"
    for member in archive.infolist():
        _validate_member_name(member.filename.rstrip("/"), database, seen)
    if database not in archive.namelist() or archive.getinfo(database).is_dir():
        raise ValueError("Backup does not contain the expected book database")
    _verified_zip(archive)
    return database


def normalize_staged_book(path, metadata):
    # Only change the extracted copy, never the source archive.
    with closing(connect_existing(path)) as db, db:
        db.execute("UPDATE company_info SET financial_year = ? WHERE book_code = ? AND financial_year <> ?",
                   (metadata["financial_year"], metadata["book_code"], metadata["financial_year"]))


def _company_metadata(path, book_code, *, verify_integrity=True):
    with closing(connect_existing(path, "ro")) as connection:
        if verify_integrity and connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Backup database failed SQLite integrity verification")
        rows = connection.execute(
            "SELECT company_name, financial_year, short_code, book_code FROM company_info"
        ).fetchall()
    if len(rows) != 1 or rows[0]["book_code"] != book_code:
        raise ValueError("Backup database does not match the selected book")
    return period_record(rows[0])


def _write_book(archive, source, code, staging, prefix=""):
    snapshot = staging / f"{code}.db"
    snapshot_database(source, snapshot)
    metadata = _company_metadata(snapshot, code)
    archive.write(snapshot, prefix + snapshot.name)
    folder = source.parent.resolve()
    sidecars = {source.name.casefold() + suffix for suffix in ("", "-wal", "-shm", "-journal")}
    for item in folder.rglob("*"):
        if item.resolve() != item:
            raise ValueError("Book folder contains a link that cannot be backed up")
        relative = item.relative_to(folder).as_posix()
        if relative.casefold() not in sidecars:
            archive.write(item, prefix + relative)
    snapshot.unlink()
    return metadata["company_name"]


def _publish_backup(draft, destination, companies):
    now = datetime.now().astimezone()
    names = ", ".join(sorted(set(companies), key=str.casefold)) or "No books"
    tmp_readme = destination.parent / f".ReadMe.{uuid4().hex}.tmp"
    try:
        tmp_readme.write_text(
            f"Backup Date: {now.date()}\n"
            f"Backup Time: {now.isoformat(timespec='seconds').split('T', 1)[1]}\n"
            f"Source Drive: {source_drive()}:\n"
            f"Company Name(s): {names}\n",
            encoding="utf-8",
        )
        os.replace(draft, destination)
        os.replace(tmp_readme, destination.parent / "ReadMe.txt")
    finally:
        tmp_readme.unlink(missing_ok=True)


def _verified_zip(archive):
    if archive.testzip() is not None:
        raise ValueError("Backup failed ZIP integrity verification")


def backup_book(book_code, target_drive=None):
    with _active_lock, closing(connect_existing(PROFILE_DB, "ro")) as registry:
        book = get_book(registry, book_code)
        destination = archive_path(book_code, target_drive)
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp_zip = destination.parent / f".{destination.name}.{uuid4().hex}.tmp"
        try:
            with TemporaryDirectory(dir=destination.parent) as temp:
                stage = Path(temp)
                with ZipFile(tmp_zip, "w", ZIP_DEFLATED) as archive:
                    company = _write_book(archive, company_path(book), book_code, stage)
                with ZipFile(tmp_zip) as archive:
                    _zip_members(archive, book_code)
                _publish_backup(tmp_zip, destination, [company])
        finally:
            tmp_zip.unlink(missing_ok=True)
    return {"book_code": book_code, "backup_zip_path": str(destination)}


def backup_all_books(target_drive=None):
    destination = all_backup_path(target_drive)
    destination.parent.mkdir(parents=True, exist_ok=True)
    companies = []
    tmp_zip = destination.parent / f".{destination.name}.{uuid4().hex}.tmp"
    try:
        with _active_lock, TemporaryDirectory(dir=destination.parent) as temp:
            stage = Path(temp)
            # Prevent book registration changes while taking the registry and Data snapshots.
            with closing(connect_existing(PROFILE_DB)) as registry, registry:
                registry.execute("BEGIN IMMEDIATE")
                profile_snapshot = stage / "Profile.db"
                snapshot_database(PROFILE_DB, profile_snapshot)
                with ZipFile(tmp_zip, "w", ZIP_DEFLATED) as archive:
                    archive.write(profile_snapshot, "Profile.db")
                    for folder in sorted(DATA_DIR.glob("*")):
                        code = folder.name
                        if not BOOK_CODE.fullmatch(code) or not folder.is_dir():
                            continue
                        database = folder / f"{code}.db"
                        if folder.resolve() != DATA_DIR.resolve() / code or database.resolve() != folder.resolve() / database.name:
                            raise ValueError(f"Invalid database location for book {code}")
                        companies.append(_write_book(archive, database, code, stage, prefix=f"Data/{code}/"))
            with ZipFile(tmp_zip) as archive:
                _verified_zip(archive)
            _publish_backup(tmp_zip, destination, companies)
    finally:
        tmp_zip.unlink(missing_ok=True)
    return {"backup_zip_path": str(destination), "book_count": len(companies)}


def _backup_files(target_drive, mode):
    root = backup_root(target_drive)
    if not root.is_dir():
        return

    for folder in sorted(root.iterdir(), key=lambda path: (not path.name.casefold().startswith("allback"), path.name.casefold())):
        if not folder.is_dir() or folder.resolve() != folder:
            continue
        if mode == "all":
            if not folder.name.casefold().startswith("all"):
                continue
            code = None
            pattern = "All*.zip"
        else:
            match = re.fullmatch(r"([0-9]{2}-[0-9]{2}-[0-9]{3,})(?:[A-Z]|SERVER)", folder.name, re.IGNORECASE)
            if not match:
                continue
            code = match[1]
            pattern = "*.zip"
        for path in sorted(folder.glob(pattern, case_sensitive=False)):
            if path.is_file() and path.resolve() == path:
                yield code, path


def _copy_member(archive, member, destination):
    with archive.open(member) as source, destination.open("wb") as copy:
        shutil.copyfileobj(source, copy)


def _archived_books(archive, mode, code=None):
    with TemporaryDirectory() as temp:
        stage = Path(temp)
        if mode == "local":
            database = stage / f"{code}.db"
            _copy_member(archive, database.name, database)
            return [_company_metadata(database, code, verify_integrity=False)]

        profile = stage / "Profile.db"
        _copy_member(archive, profile.name, profile)
        members = {member.filename for member in archive.infolist() if not member.is_dir()}
        with closing(connect_existing(profile, "ro")) as registry:
            rows = registry.execute(
                "SELECT company_name, financial_year, short_code, book_code FROM books"
            ).fetchall()
        return [
            period_record(row) for row in rows
            if BOOK_CODE.fullmatch(row["book_code"])
            and f'Data/{row["book_code"]}/{row["book_code"]}.db' in members
        ]


def list_backups(target_drive=None, mode="local"):
    backups = []
    for code, path in _backup_files(target_drive, mode):
        try:
            with ZipFile(path) as archive:
                books = _archived_books(archive, mode, code)
        except (BadZipFile, KeyError, OSError, RuntimeError, ValueError, sqlite3.DatabaseError):
            # An unreadable archive must not prevent other backups from being listed.
            continue
        backups.extend({**book, "backup_zip_path": str(path), "mode": mode} for book in books)
    return sorted(backups, key=lambda book: (book["company_name"].casefold(), book["financial_year"], book["book_code"]))


def _expire_inspected_archives():
    now = monotonic()
    for token, upload in list(_inspected.items()):
        if upload[0] <= now:
            del _inspected[token]
            upload[1].cleanup()


def clear_inspected_archives():
    with _inspected_lock:
        for _, folder, _, _, _ in _inspected.values():
            folder.cleanup()
        _inspected.clear()


def inspect_uploaded_backup(file, filename):
    if not filename or PureWindowsPath(filename).suffix.lower() != ".zip":
        raise ValueError("Choose a ZIP backup file")
    source_name = PureWindowsPath(filename).name
    folder = TemporaryDirectory(prefix="emedix-restore-")
    try:
        path = Path(folder.name) / "backup.zip"
        with path.open("wb") as output:
            shutil.copyfileobj(file, output)
        with ZipFile(path) as archive:
            names = archive.namelist()
            if "Profile.db" in names and any(name.startswith("Data/") for name in names):
                mode = "all"
                _verified_zip(archive)
                books = _archived_books(archive, mode)
            else:
                codes = [name[:-3] for name in names if name.endswith(".db") and BOOK_CODE.fullmatch(name[:-3])]
                if len(codes) != 1:
                    raise ValueError("ZIP is not an All Backup or a single-book backup")
                mode = "local"
                _zip_members(archive, codes[0])
                books = _archived_books(archive, mode, codes[0])
        if not books:
            raise ValueError("ZIP contains no restorable books")
        token = uuid4().hex
        with _inspected_lock:
            _expire_inspected_archives()
            _inspected[token] = (monotonic() + _inspection_lifetime, folder, mode, {book["book_code"] for book in books}, source_name)
    except BaseException:
        folder.cleanup()
        raise
    return {
        "mode": mode, "books": books, "temp_token": token, "filename": source_name,
    }


class OverwriteRequired(Exception):
    def __init__(self, book_code, company_name):
        self.detail = {
            "conflict_type": "overwrite_required",
            "book_code": book_code,
            "company_name": company_name,
        }


def restore_inspected_backup(token, mode, book_code, confirm_overwrite=False):
    with _inspected_lock:
        _expire_inspected_archives()
        upload = _inspected.get(token)
        if upload is None:
            raise FileNotFoundError("This browsed ZIP is no longer available. Browse for it again.")
        _, folder, inspected_mode, codes, source_name = upload
        if mode != inspected_mode or book_code not in codes:
            raise ValueError("Select a book from the browsed ZIP")
        result = _restore_selected_book(
            Path(folder.name) / "backup.zip", mode, book_code, confirm_overwrite, source_name=source_name
        )
        del _inspected[token]
        folder.cleanup()
        return result


def _write_restore_note(folder, backup, restored_at):
    note = folder / "ReadMe.txt"
    if note.is_symlink() or (note.exists() and note.resolve() != folder.resolve() / note.name):
        raise ValueError("Invalid restore README location")
    with note.open("a", encoding="utf-8") as file:
        file.write(f"\nRestored Date & Time: {restored_at}\nSource backup ZIP: {backup}\n")


def _log_backup_restore(backup, restored_at):
    note = backup.parent / "ReadMe.txt"
    if note.is_file() and not note.is_symlink() and note.resolve() == backup.parent.resolve() / note.name:
        with note.open("a", encoding="utf-8") as file:
            file.write(f"\nLast Restored: {restored_at}\n")


def _is_corrupt_database(error):
    return (getattr(error, "sqlite_errorcode", 0) & 0xff) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _prepare_database_replacement(destination, *, allow_corrupt=False):
    try:
        with closing(connect_existing(destination)) as connection:
            if connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise ValueError("The current book database is busy")
    except sqlite3.DatabaseError as error:
        if not allow_corrupt or not _is_corrupt_database(error):
            raise
    if any(Path(str(destination) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("The current book database has open SQLite files")


def restore_book(book_code, target_drive=None):
    with _active_lock, closing(connect_existing(PROFILE_DB, "ro")) as registry:
        book = get_book(registry, book_code)
        destination = DATA_DIR / book_code / f"{book_code}.db"
        if destination.resolve() != DATA_DIR.resolve() / book_code / destination.name:
            raise ValueError("Book database is outside the data directory")
        if not destination.is_file() or company_path(book).resolve() != destination.resolve():
            raise ValueError("The active book must be stored in its Data folder")
        wait_for_book_connections(book_code)
        backup = archive_path(book_code, target_drive)
        with TemporaryDirectory(dir=destination.parent) as temp:
            with ZipFile(backup) as archive:
                member = _zip_members(archive, book_code)
                restored = Path(archive.extract(member, temp))
            metadata = _company_metadata(restored, book_code)
            normalize_staged_book(restored, metadata)
            for key in ("company_name", "financial_year", "short_code"):
                if metadata[key] != book[key]:
                    raise ValueError("Backup belongs to a different company or financial year")
            _prepare_database_replacement(destination)
            restored_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            restored.replace(destination)
            _write_restore_note(destination.parent, backup, restored_at)
            _log_backup_restore(backup, restored_at)
    return metadata


def _extract_selected_book(archive, code, mode, stage):
    database = f"{code}.db"
    if mode == "local":
        _zip_members(archive, code)
        members = [(member, member.filename) for member in archive.infolist()]
    else:
        prefix = f"Data/{code}/"
        members = [
            (member, member.filename[len(prefix):])
            for member in archive.infolist()
            if member.filename.startswith(prefix) and member.filename != prefix
        ]
    seen = set()
    for member, relative in members:
        name = relative.rstrip("/")
        _validate_member_name(name, database, seen)
        destination = stage.joinpath(*name.split("/"))
        if member.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            _copy_member(archive, member, destination)
    restored = stage / database
    if not restored.is_file():
        raise ValueError("Backup does not contain the selected book")
    return restored


def restore_create_book(backup_zip_path, mode, book_code, confirm_overwrite=False):
    supplied = Path(backup_zip_path)
    if not BOOK_CODE.fullmatch(book_code) or not supplied.is_absolute():
        raise ValueError("Select a book from the backup list")
    approved = any(
        path == supplied and (mode == "all" or code == book_code)
        for code, path in _backup_files(PureWindowsPath(backup_zip_path).drive, mode)
    )
    if not approved:
        raise ValueError("Select a book from the backup list")
    return _restore_selected_book(supplied, mode, book_code, confirm_overwrite)


def _restore_target(registry, book_code, metadata, confirm_overwrite):
    name = " ".join(metadata["company_name"].split()).casefold()
    for row in registry.execute("SELECT company_name, financial_year, book_code FROM books WHERE book_code <> ?", (book_code,)):
        if (" ".join(row["company_name"].split()).casefold() == name
                and period_record(row)["financial_year"] == metadata["financial_year"]):
            raise ValueError("This business already has a different book for this financial period")
    existing = registry.execute(
        "SELECT company_name, database_path FROM books WHERE book_code = ?", (book_code,)
    ).fetchone()
    folder = DATA_DIR / book_code
    destination = folder / f"{book_code}.db"
    if folder.resolve() != DATA_DIR.resolve() / book_code or destination.resolve() != folder.resolve() / destination.name:
        raise ValueError("Book database is outside the data directory")

    owners = []
    if existing:
        owners.append(existing["company_name"])
    if destination.is_file():
        try:
            owners.append(_company_metadata(destination, book_code, verify_integrity=False)["company_name"])
        except (sqlite3.DatabaseError, ValueError) as error:
            if not existing or not isinstance(error, sqlite3.DatabaseError) or not _is_corrupt_database(error):
                raise ValueError("Could not identify the book already on disk") from error

    if owners:
        if any(owner.strip().casefold() != metadata["company_name"].strip().casefold() for owner in owners):
            return generate_book_code(metadata["financial_year"], connection=registry)
        if not confirm_overwrite:
            raise OverwriteRequired(book_code, metadata["company_name"])
        if existing and not IS_FROZEN:
            registered = Path(existing["database_path"] or "")
            if registered.is_file() and registered.resolve() != destination.resolve():
                raise ValueError("The existing book is stored outside its Data folder")
    elif folder.exists():
        # An orphaned folder with no company record cannot be safely overwritten.
        return generate_book_code(metadata["financial_year"], connection=registry)
    if company_code_conflicts(registry, metadata["company_name"], metadata["short_code"], book_code):
        if owners:
            raise ValueError("This existing book shares a company code with another hospital. Resolve the existing code conflict before overwriting.")
        return generate_book_code(metadata["financial_year"], connection=registry)
    return book_code


def _restore_selected_book(supplied, mode, book_code, confirm_overwrite=False, *, source_name=None):
    ensure_profile_schema()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _active_lock, TemporaryDirectory(dir=DATA_DIR) as temp:
        stage = Path(temp) / "book"
        previous = Path(temp) / "previous"
        stage.mkdir()
        with ZipFile(supplied) as archive:
            restored = _extract_selected_book(archive, book_code, mode, stage)
        metadata = _company_metadata(restored, book_code)
        normalize_staged_book(restored, metadata)
        wait_for_book_connections(book_code)
        published = False
        try:
            with closing(connect_existing(PROFILE_DB)) as registry, registry:
                registry.execute("BEGIN IMMEDIATE")
                target_code = _restore_target(registry, book_code, metadata, confirm_overwrite)
                folder = DATA_DIR / target_code
                destination = folder / f"{target_code}.db"
                if target_code != book_code:
                    metadata["book_code"] = target_code
                    metadata["short_code"] = target_code.rsplit("-", 1)[-1]
                    with closing(connect_existing(restored)) as company, company:
                        company.execute(
                            "UPDATE company_info SET book_code = ?, short_code = ? WHERE book_code = ?",
                            (target_code, metadata["short_code"], book_code),
                        )
                    restored.rename(stage / destination.name)
                restored_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                _write_restore_note(stage, source_name or supplied, restored_at)
                if folder.exists():
                    if not folder.is_dir():
                        raise ValueError("Book folder is not a directory")
                    if destination.is_file():
                        _prepare_database_replacement(destination, allow_corrupt=True)
                    folder.rename(previous)
                stage.rename(folder)
                published = True
                registry.execute(
                    "INSERT INTO books (company_name, financial_year, short_code, book_code, database_path, is_deleted) "
                    "VALUES (?, ?, ?, ?, ?, 0) ON CONFLICT(book_code) DO UPDATE SET "
                    "company_name=excluded.company_name, financial_year=excluded.financial_year, "
                    "short_code=excluded.short_code, database_path=excluded.database_path, is_deleted=0",
                    (*[metadata[key] for key in ("company_name", "financial_year", "short_code", "book_code")],
                     str(destination)),
                )
        except Exception:
            if published:
                folder.rename(stage)
            if previous.exists():
                previous.rename(folder)
            raise
        sync_profile_mirror()
        _log_backup_restore(supplied, restored_at)
    return metadata


def _restore_all_from_zip(path, source_name=None):
    with ZipFile(path) as archive:
        _verified_zip(archive)
        books = _archived_books(archive, "all")
    codes = list(dict.fromkeys(book["book_code"] for book in books))
    if not codes:
        raise ValueError("ZIP contains no restorable books")
    restored, failed = [], []
    for code in codes:
        try:
            restored.append(_restore_selected_book(path, "all", code, source_name=source_name))
        except OverwriteRequired:
            failed.append({"book_code": code, "reason": "Existing book skipped to protect its data."})
        except (BadZipFile, KeyError, OSError, ValueError, sqlite3.DatabaseError) as error:
            failed.append({"book_code": code, "reason": str(error)})
    return {"restored": restored, "failed": failed}


def restore_all_books(backup_zip_path, temp_token):
    if temp_token:
        with _inspected_lock:
            _expire_inspected_archives()
            upload = _inspected.get(temp_token)
            if upload is None:
                raise FileNotFoundError("This browsed ZIP is no longer available. Browse for it again.")
            _, folder, mode, _, source_name = upload
            if mode != "all":
                raise ValueError("Select an All Backup ZIP")
            result = _restore_all_from_zip(Path(folder.name) / "backup.zip", source_name)
            del _inspected[temp_token]
            folder.cleanup()
            return result

    path = Path(backup_zip_path)
    if not path.is_absolute() or not any(
        approved == path for _, approved in _backup_files(PureWindowsPath(backup_zip_path).drive, "all")
    ):
        raise ValueError("Select an All Backup ZIP from the backup list")
    return _restore_all_from_zip(path)
