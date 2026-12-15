from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from typing import BinaryIO
from uuid import uuid4

from sqlalchemy import create_engine, inspect, Date, Float, Integer, String, cast, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import BACKEND_DIR
from sqlalchemy.pool import NullPool
from app.dependencies.database import template_engine
from app.services.book_service import company_connection, company_path, connect_existing
from app.models.personnel import DesignationHistory, PersonnelBase, QualificationHistory, StaffProfile
from app.schemas.personnel import HistoryKind


staff = StaffProfile.__table__
designations = DesignationHistory.__table__
qualifications = QualificationHistory.__table__
spec = json.loads(Path(__file__).with_name("personnel_reference.json").read_text(encoding="utf-8"))
uploads = BACKEND_DIR / "uploads" / "personnel"
_personnel_engine = ContextVar("personnel_engine")


@contextmanager
def personnel_book(book_code):
    if not book_code:
        raise PersonnelError(400, "Open a book first")
    with company_connection(book_code, check_same_thread=False) as (book, _):
        path = company_path(book)
        engine = create_engine(
            template_engine.url, creator=lambda: connect_existing(path, check_same_thread=False), poolclass=NullPool
        )
        token = _personnel_engine.set(engine)
        try:
            ensure_personnel_schema()
            yield
        finally:
            _personnel_engine.reset(token)
            engine.dispose()


HISTORY = {
    "designations": (designations, "desig_history_id", "DH", "appointment_date", "appointment_doc", "Appt"),
    "qualifications": (qualifications, "qual_history_id", "QH", "qualified_date", "qualified_doc", "Qual"),
}
ASSIGNMENTS = {"clinical_division", "clinical_field", "assigned_departments", "assigned_shift"}
HIDDEN = "Inactive & Hidden"


class PersonnelError(ValueError):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@contextmanager
def write_transaction():
    try:
        with _personnel_engine.get().begin() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            yield connection
    except IntegrityError as error:
        raise PersonnelError(409, "Personnel record conflicts with existing data") from error


def _values(table, payload):
    values = {}
    for column in table.columns:
        key = column.name
        if key not in payload or column.primary_key or column.foreign_keys:
            continue
        value = payload[key]
        if isinstance(value, str):
            value = value.strip() or None
        if isinstance(column.type, Date):
            if value not in (None, "<None>"):
                try:
                    value = date.fromisoformat(value)
                except (ValueError, TypeError) as error:
                    raise PersonnelError(422, f"{key} must be a valid ISO date") from error
            else:
                value = None
            if key == "dob" and value is not None and value > date.today():
                raise PersonnelError(422, "Date of birth cannot be in the future")
        elif isinstance(column.type, Float):
            if value not in (None, "<None>"):
                try:
                    value = float(value)
                except (ValueError, TypeError) as error:
                    raise PersonnelError(422, f"{key} must be a number") from error
                limit = 90 if key == "latitude" else 180
                if not math.isfinite(value) or not -limit <= value <= limit:
                    raise PersonnelError(422, f"{key} must be between {-limit} and {limit}")
            else:
                value = None
        elif isinstance(column.type, String) and value is not None:
            if not isinstance(value, str):
                raise PersonnelError(422, f"{key} must be text")
            if key in ASSIGNMENTS:
                parts = [part.strip() for part in value.split(";") if part.strip() not in ("", "<None>")]
                if len(parts) > 3:
                    raise PersonnelError(422, f"{key} accepts at most 3 semicolon-separated values")
                value = ";".join(parts) or "<None>"
            if len(value) > column.type.length:
                raise PersonnelError(422, f"{key} must be at most {column.type.length} characters")
        if key == "staff_name" and not value:
            raise PersonnelError(422, "Staff name is required")
        if key == "profile_status" and value not in ("<None>", "Active & Visible", HIDDEN):
            raise PersonnelError(422, "Invalid profile status")
        values[key] = value
    return values


def _serial(column, prefix):
    return cast(func.substr(column, len(prefix) + 1), Integer)


def _next_id(connection, table, key, prefix):
    maximum = connection.scalar(select(func.max(_serial(table.c[key], prefix))))
    return f"{prefix}{(maximum or 0) + 1:04d}"


def _get_staff(connection, staff_id):
    row = connection.execute(select(staff).where(staff.c.staff_id == staff_id)).mappings().one_or_none()
    if row is None:
        raise PersonnelError(404, "Staff profile not found")
    return dict(row)


def _history_rows(connection, staff_id, kind):
    table, key, prefix, dated, _, _ = HISTORY[kind]
    return [
        {**row, "serial_no": index}
        for index, row in enumerate(connection.execute(
            select(table).where(table.c.staff_id == staff_id)
            .order_by(table.c[dated].desc(), _serial(table.c[key], prefix).desc())
        ).mappings(), 1)
    ]


def _profile(connection, staff_id):
    row = {
        **_get_staff(connection, staff_id),
        "designation_history": _history_rows(connection, staff_id, "designations"),
        "qualification_history": _history_rows(connection, staff_id, "qualifications"),
    }
    row["revision"] = sha256(json.dumps(row, default=str, sort_keys=True).encode()).hexdigest()
    return row


def _sync_latest(connection, staff_id, kind):
    latest = next(iter(_history_rows(connection, staff_id, kind)), {})
    if kind == "designations":
        values = {"designation": latest.get("designation"), "designation_history_id": latest.get("desig_history_id")}
    else:
        values = {
            "qualification": latest.get("qualification"),
            "qualified_discipline": latest.get("qualified_discipline"),
            "qualification_history_id": latest.get("qual_history_id"),
        }
    connection.execute(update(staff).where(staff.c.staff_id == staff_id).values(**values))


def ensure_personnel_schema():
    with write_transaction() as connection:
        PersonnelBase.metadata.create_all(connection)
        inspector = inspect(connection)
        quote = connection.dialect.identifier_preparer.quote
        for table in (staff, designations, qualifications):
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing:
                    continue
                if column.primary_key or not column.nullable:
                    raise PersonnelError(409, f"{table.name} requires a schema migration")
                sql_type = column.type.compile(dialect=connection.dialect)
                connection.exec_driver_sql(
                    f"ALTER TABLE {quote(table.name)} ADD COLUMN {quote(column.name)} {sql_type}"
                )


def _replace_history(connection, staff_id, kind, rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise PersonnelError(422, "History must contain a list of records")
    table, key, prefix, _, _, _ = HISTORY[kind]
    existing = {row[key] for row in _history_rows(connection, staff_id, kind)}
    kept, mapping = set(), {}
    seen = set()
    for row in rows:
        provisional = row.get(key)
        if provisional is not None and (not isinstance(provisional, str) or provisional in seen):
            raise PersonnelError(422, "Invalid or duplicate history record ID")
        if provisional:
            seen.add(provisional)
        values = _values(table, row)
        if provisional in existing:
            record_id = provisional
            if values:
                connection.execute(update(table).where(table.c[key] == record_id).values(**values))
        else:
            record_id = _next_id(connection, table, key, prefix)
            connection.execute(insert(table).values(**{key: record_id, "staff_id": staff_id}, **values))
            if provisional:
                mapping[provisional] = record_id
        kept.add(record_id)
    if existing - kept:
        connection.execute(delete(table).where(table.c[key].in_(existing - kept)))
    _sync_latest(connection, staff_id, kind)
    return mapping


def _save_staff(payload, staff_id=None):
    with write_transaction() as connection:
        values = _values(staff, payload)
        if values.get("photo") is not None:
            values.pop("photo")
        if staff_id is None:
            if not values.get("staff_name"):
                raise PersonnelError(422, "Staff name is required")
            staff_id = _next_id(connection, staff, "staff_id", "STF")
            connection.execute(insert(staff).values(staff_id=staff_id, **values))
        else:
            expected = payload.get("expected_revision")
            if expected is not None and _profile(connection, staff_id)["revision"] != expected:
                raise PersonnelError(409, "This profile changed in another session. Reopen Personnel Profile and try again.")
            _get_staff(connection, staff_id)
            if values:
                connection.execute(update(staff).where(staff.c.staff_id == staff_id).values(**values))
        mappings = {}
        for field, kind in (("designation_history", "designations"), ("qualification_history", "qualifications")):
            if field in payload:
                mappings[kind] = _replace_history(connection, staff_id, kind, payload[field])
        return {**_profile(connection, staff_id), "history_id_map": mappings}


def staff_lookups(book_code):
    from app.routers.clinical_workspace import dynamic_categories, fixed_lookups, lookup_items, workspace_db

    options = {**fixed_lookups(), **{key: [] for key in dynamic_categories()}}
    with workspace_db(book_code) as db:
        for row in lookup_items(db):
            options[row["category"]].append(row["value"])
    return options


def list_staff(discipline: str | None = None, search: str | None = None, include_hidden: bool = False,
               include_history: bool = False):
    visible = staff.c.profile_status != HIDDEN
    query = select(staff)
    if not include_hidden:
        query = query.where(visible)
    if discipline:
        query = query.where(staff.c.qualified_discipline == discipline)
    if search and search.strip():
        query = query.where(or_(*(column.contains(search.strip(), autoescape=True) for column in (
            staff.c.staff_name, staff.c.staff_id, staff.c.initial, staff.c.designation,
        ))))
    with _personnel_engine.get().connect() as connection:
        counts = {name: 0 for name in spec["lookups"]["Qualified_Discipline"] if name != "<None>"}
        for name, count in connection.execute(
            select(staff.c.qualified_discipline, func.count()).where(visible).group_by(staff.c.qualified_discipline)
        ):
            if name and name != '<None>':
                counts[name] = count
        rows = [dict(row) for row in connection.execute(query.order_by(staff.c.staff_name, staff.c.staff_id)).mappings()]
        if include_history:
            rows = [_profile(connection, row["staff_id"]) for row in rows]
    return {"staff": rows, "counts": counts}


def get_staff(staff_id: str):
    with _personnel_engine.get().connect() as connection:
        return _profile(connection, staff_id)


def create_staff(payload: dict):
    return _save_staff(payload)


def update_staff(staff_id: str, payload: dict):
    return _save_staff(payload, staff_id)


def hide_staff(staff_id: str):
    with write_transaction() as connection:
        _get_staff(connection, staff_id)
        connection.execute(update(staff).where(staff.c.staff_id == staff_id).values(profile_status=HIDDEN))


def _upload_folder(staff_id):
    if not re.fullmatch(r"STF[0-9]{4,}", staff_id):
        raise PersonnelError(404, "Staff profile not found")
    folder = uploads / staff_id
    if folder.is_symlink() or folder.resolve() != uploads.resolve() / staff_id:
        raise PersonnelError(409, "Invalid personnel upload directory")
    return folder


def upload_photo(staff_id: str, file: BinaryIO):
    data = file.read(5 * 1024 * 1024 + 1)
    if len(data) > 5 * 1024 * 1024:
        raise PersonnelError(413, "Photo must be 5 MB or smaller")
    if data.startswith(b"\xff\xd8\xff"):
        suffix = ".jpg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        suffix = ".png"
    elif data.startswith((b"GIF87a", b"GIF89a")):
        suffix = ".gif"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        suffix = ".webp"
    else:
        raise PersonnelError(422, "Choose a JPEG, PNG, GIF or WebP photo")
    folder = _upload_folder(staff_id)
    filename = "Photo_" + uuid4().hex + suffix
    path = folder / filename
    written = False
    try:
        with write_transaction() as connection:
            _get_staff(connection, staff_id)
            folder.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                written = True
                output.write(data)
            connection.execute(update(staff).where(staff.c.staff_id == staff_id).values(photo=filename))
            revision = _profile(connection, staff_id)["revision"]
    except Exception:
        if written:
            path.unlink(missing_ok=True)
        raise
    return {"photo": filename, "revision": revision}


def get_photo_path(staff_id: str):
    with _personnel_engine.get().connect() as connection:
        filename = _get_staff(connection, staff_id)["photo"]
    if not filename or not re.fullmatch(r"Photo_[a-f0-9]{32}\.(jpg|png|gif|webp)", filename):
        raise PersonnelError(404, "Photo not found")
    return _upload_path(staff_id, filename)


def _upload_path(staff_id, filename):
    folder = _upload_folder(staff_id)
    path = folder / filename
    if path.resolve() != folder.resolve() / filename or not path.is_file():
        raise PersonnelError(404, "File not found")
    return path


def upload_document(staff_id: str, file: BinaryIO, kind: HistoryKind, history_id: str | None = None):
    data = file.read(75 * 1024)
    if len(data) >= 75 * 1024:
        raise PersonnelError(413, "PDF must be smaller than 75 KB")
    if not data.startswith(b"%PDF-"):
        raise PersonnelError(422, "Choose a PDF document")
    table, key, _, _, field, prefix = HISTORY[kind]
    folder = _upload_folder(staff_id)
    path = None
    try:
        with write_transaction() as connection:
            _get_staff(connection, staff_id)
            if history_id and not connection.scalar(
                select(table.c[key]).where(table.c[key] == history_id, table.c.staff_id == staff_id)
            ):
                raise PersonnelError(404, "History record not found")
            folder.mkdir(parents=True, exist_ok=True)
            registered_names = set(connection.scalars(select(table.c[field]).where(table.c.staff_id == staff_id)))
            for index in range(1, 100):
                candidate = folder / f"{prefix}_{staff_id}_{index:02d}.pdf"
                if candidate.name in registered_names:
                    continue
                try:
                    output = candidate.open("xb")
                except FileExistsError:
                    continue
                path = candidate
                with output:
                    output.write(data)
                break
            if path is None:
                raise PersonnelError(409, "No document numbers are available")
            if history_id:
                connection.execute(update(table).where(table.c[key] == history_id).values({field: path.name}))
            revision = _profile(connection, staff_id)["revision"]
    except Exception:
        if path is not None:
            path.unlink(missing_ok=True)
        raise
    return {"filename": path.name, "revision": revision}


def get_document_path(staff_id: str, filename: str):
    if not re.fullmatch(rf"(Appt|Qual)_{re.escape(staff_id)}_(0[1-9]|[1-9][0-9])\.pdf", filename):
        raise PersonnelError(404, "Document not found")
    with _personnel_engine.get().connect() as connection:
        _get_staff(connection, staff_id)
        kind = "designations" if filename.startswith("Appt_") else "qualifications"
        table, key, _, _, field, _ = HISTORY[kind]
        if not connection.scalar(select(table.c[key]).where(table.c.staff_id == staff_id, table.c[field] == filename)):
            raise PersonnelError(404, "Document not found")
    return _upload_path(staff_id, filename)


def list_history(staff_id: str, kind: HistoryKind):
    with _personnel_engine.get().connect() as connection:
        _get_staff(connection, staff_id)
        return _history_rows(connection, staff_id, kind)


def get_history(staff_id: str, kind: HistoryKind, history_id: str):
    with _personnel_engine.get().connect() as connection:
        key = HISTORY[kind][1]
        row = next((row for row in _history_rows(connection, staff_id, kind) if row[key] == history_id), None)
        if row is None:
            raise PersonnelError(404, "History record not found")
        return row


def add_history(staff_id: str, kind: HistoryKind, payload: dict):
    table, key, prefix, _, _, _ = HISTORY[kind]
    with write_transaction() as connection:
        _get_staff(connection, staff_id)
        history_id = _next_id(connection, table, key, prefix)
        connection.execute(insert(table).values(**{key: history_id, "staff_id": staff_id}, **_values(table, payload)))
        _sync_latest(connection, staff_id, kind)
        return get_history_row(connection, staff_id, kind, history_id)


def get_history_row(connection, staff_id, kind, history_id):
    key = HISTORY[kind][1]
    return next(row for row in _history_rows(connection, staff_id, kind) if row[key] == history_id)


def update_history(staff_id: str, kind: HistoryKind, history_id: str, payload: dict):
    table, key, _, _, _, _ = HISTORY[kind]
    with write_transaction() as connection:
        target = table.c[key] == history_id, table.c.staff_id == staff_id
        if not connection.scalar(select(table.c[key]).where(*target)):
            raise PersonnelError(404, "History record not found")
        values = _values(table, payload)
        if values:
            connection.execute(update(table).where(*target).values(**values))
        _sync_latest(connection, staff_id, kind)
        return get_history_row(connection, staff_id, kind, history_id)


def delete_history(staff_id: str, kind: HistoryKind, history_id: str):
    table, key, _, _, _, _ = HISTORY[kind]
    with write_transaction() as connection:
        if not connection.execute(delete(table).where(table.c[key] == history_id, table.c.staff_id == staff_id)).rowcount:
            raise PersonnelError(404, "History record not found")
        _sync_latest(connection, staff_id, kind)
