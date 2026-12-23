import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, JsonValue

from app.config import settings
from app.core.config import TEMPLATE_DB
from app.services.credential_fields import SCHEMA, projection, schema_fields
from app.services.book_service import connect_existing

router = APIRouter(prefix="/api/v1/business-credentials", tags=["Business Credentials"])
DATABASE = settings.emedix_business_credentials_db or TEMPLATE_DB
SECTIONS = {
    "legal": {"Firm_Profile": ("Firm_ID", "Firm_History_ID"), "Legal_Persons": ("Legal_Person_ID",)},
    "print-entities": {"Print_Entity": ("Print_Entity_ID",)},
    "print-formats": {"Print_Format": ("Print_Format_ID",)},
    "registrations": {"Reg_And_License": ("Reg_ID",), "Renewals": ("Reg_ID", "History_ID")},
}
EXTRA_COLUMNS = {
    "Firm_Profile": ("Primary_Username", "Firm_Logo_Data", "Legal_Document_Data"),
    "Legal_Persons": ("Legal_Person_Username", "Legal_Person_Document_Data"),
    "Print_Entity": ("Bank_Qr_Data",),
    "Reg_And_License": ("Authority_Username", "Name", "Current_Reg_Doc_Data"),
    "Renewals": ("Prev_Reg_Doc_Data",),
}


class SectionUpdate(BaseModel):
    revision: str
    tables: dict[str, list[dict[str, JsonValue]]]
    delete_entities: list[int] = Field(default_factory=list)


class DraftUpdate(BaseModel):
    draft: dict[str, JsonValue] | None


def columns(db, table):
    return {row["name"] for row in db.execute(f'PRAGMA table_info("{table}")')}


def connect(mode):
    try:
        return connect_existing(DATABASE, mode)
    except (OSError, sqlite3.OperationalError) as error:
        handle_lock(error)
        raise HTTPException(503, "The configured Business Credentials database is unavailable.") from error


def handle_lock(error):
    code = getattr(error, "sqlite_errorcode", 0) & 0xff
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        raise HTTPException(503, "TriSki.db is busy. Finish the other transaction and retry.") from error


def schema_ready(db):
    required = {table for tables in SECTIONS.values() for table in tables} | {"Business_Credentials_Draft"}
    present = {row["name"].casefold() for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return all(table.casefold() in present for table in required) and all(
        set(fields) <= columns(db, table) for table, fields in EXTRA_COLUMNS.items()
    )


def initialize(db):
    db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA.read_text(encoding="utf-8"))
    for table, fields in EXTRA_COLUMNS.items():
        for field in set(fields) - columns(db, table):
            db.execute(f'ALTER TABLE "{table}" ADD COLUMN "{field}" TEXT')
    db.commit()


@contextmanager
def credentials_db(mode):
    try:
        with closing(connect("ro")) as db:
            ready = schema_ready(db)
            if ready and mode == "ro":
                with db:
                    yield db
                return
        if not ready:
            with closing(connect("rw")) as db, db:
                initialize(db)
        with closing(connect(mode)) as db, db:
            yield db
    except sqlite3.OperationalError as error:
        handle_lock(error)
        raise


def snapshot(db, tables):
    rows = {}
    for table, keys in tables.items():
        order = ", ".join(f'"{key}"' for key in keys)
        rows[table] = [dict(row) for row in db.execute(f'SELECT {projection(table)} FROM "{table}" ORDER BY {order}')]
    revision = hashlib.sha256(json.dumps(rows, sort_keys=True, default=str).encode()).hexdigest()
    return {"revision": revision, "tables": rows}


def write_rows(db, table, keys, records):
    allowed = set(schema_fields()[table])
    seen = set()
    for row in records:
        key = tuple(row.get(field) for field in keys)
        if key in seen or any(type(value) is not int or value < 1 for value in key):
            raise HTTPException(422, f"Invalid or duplicate ID in {table}.")
        if set(row) - allowed or any(type(value) not in (str, int, float, bool, type(None)) for value in row.values()):
            raise HTTPException(422, f"Invalid fields in {table}.")
        seen.add(key)
        names = ", ".join(f'"{name}"' for name in row)
        args = ", ".join("?" for _ in row)
        conflict = ", ".join(f'"{name}"' for name in keys)
        updates = ", ".join(f'"{name}"=excluded."{name}"' for name in row if name not in keys)
        action = f"DO UPDATE SET {updates}" if updates else "DO NOTHING"
        db.execute(f'INSERT INTO "{table}" ({names}) VALUES ({args}) ON CONFLICT ({conflict}) {action}', tuple(row.values()))
    return seen


@router.get("/drafts/{browser_id}")
def list_drafts(browser_id: UUID):
    with credentials_db("ro") as db:
        rows = db.execute("SELECT kind,payload FROM Business_Credentials_Draft WHERE browser_id=?", (str(browser_id),))
        return {row["kind"]: json.loads(row["payload"]) for row in rows}


@router.put("/drafts/{browser_id}/{kind}")
def save_draft(browser_id: UUID, kind: Literal["constitution", "renewals"], update: DraftUpdate):
    with credentials_db("rw") as db:
        key = (str(browser_id), kind)
        if update.draft:
            db.execute("""
                INSERT INTO Business_Credentials_Draft (browser_id,kind,payload) VALUES (?,?,?)
                ON CONFLICT (browser_id,kind) DO UPDATE SET payload=excluded.payload
            """, (*key, json.dumps(update.draft)))
        else:
            db.execute("DELETE FROM Business_Credentials_Draft WHERE browser_id=? AND kind=?", key)
        return {"saved": True}


def section_tables(section):
    if section not in SECTIONS:
        raise HTTPException(404, "Unknown Business Credentials section.")
    return SECTIONS[section]


@router.get("/{section}")
def get_section(section: str):
    tables = section_tables(section)
    with credentials_db("ro") as db:
        db.execute("BEGIN")
        return snapshot(db, tables)


@router.put("/{section}")
def save_section(section: str, update: SectionUpdate):
    tables = section_tables(section)
    if set(update.tables) != set(tables):
        raise HTTPException(422, "Send all tables for the selected section.")
    try:
        with credentials_db("rw") as db:
            db.execute("BEGIN IMMEDIATE")
            before = snapshot(db, tables)
            if before["revision"] != update.revision:
                raise HTTPException(409, "Data has changed. Reload the page before saving again.")
            for table, keys in tables.items():
                ids = write_rows(db, table, keys, update.tables[table])
                if table == "Print_Entity":
                    for old in before["tables"][table]:
                        key = old["Print_Entity_ID"]
                        if key in update.delete_entities and (key,) not in ids:
                            if old["Is_Locked"]:
                                raise HTTPException(409, "A locked print entity cannot be deleted.")
                            db.execute("DELETE FROM Print_Entity WHERE Print_Entity_ID=?", (key,))
                elif table == "Renewals":
                    for old in before["tables"][table]:
                        key = (old["Reg_ID"], old["History_ID"])
                        if key not in ids:
                            db.execute("DELETE FROM Renewals WHERE Reg_ID=? AND History_ID=?", key)
            return snapshot(db, tables)
    except sqlite3.IntegrityError as error:
        raise HTTPException(422, "The records violate a database constraint.") from error
