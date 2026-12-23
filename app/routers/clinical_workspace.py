from contextlib import closing, contextmanager
import json
import logging
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, Field

from app.services.credential_fields import add_username_columns, projection, schema_fields
from app.services.book_service import company_connection, connect_existing
from app.core.config import TEMPLATE_DB


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["Drop-down List", "Doctor's Desk"])
BookCode = Annotated[str | None, Header(alias="X-Book-Code")]

FIXED_CATEGORIES = {
    "Gender", "Blood_Group", "Marital_Status", "Profile_Status", "Name_Prefix",
    "Work_Status", "Care_Of_Relationship", "Appointment_Type",
}
DESK_CATEGORIES = {
    "Desk_Drug", "Desk_Lab_Test", "Desk_Service", "Desk_IP_Subject", "Desk_Condition",
    "Desk_Drug_Type", "Desk_Drug_Period", "Desk_Drug_When", "Desk_Remarks",
    "Desk_IP_Entry_Type", "Desk_Care_Plan_Status", "Desk_Referral_Doctor",
}


@contextmanager
def workspace_db(code):
    if not code:
        raise HTTPException(400, "Open a book first")
    try:
        with company_connection(code, write=True, check_same_thread=False) as (_, db):
            yield db
    except (FileNotFoundError, LookupError) as error:
        raise HTTPException(404, "The selected book is unavailable") from error
    except HTTPException:
        raise
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except Exception as error:
        logger.exception("Active-book clinical workspace database operation failed")
        raise HTTPException(500, "The book database operation failed") from error


def ensure_dropdowns(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS emedix_dropdown_items (
            id TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            value TEXT NOT NULL COLLATE NOCASE,
            UNIQUE(category, value)
        )
    """)


def lookup_items(db):
    ensure_dropdowns(db)
    return [dict(row) for row in db.execute(
        "SELECT id, category, value FROM emedix_dropdown_items ORDER BY category, value"
    )]


def fixed_lookups():
    from app.services.personnel_service import spec

    return {key: spec["lookups"].get(key, []) for key in sorted(FIXED_CATEGORIES)}


def dynamic_categories():
    from app.services.personnel_service import spec

    return sorted((set(spec["lookups"]) - FIXED_CATEGORIES) | DESK_CATEGORIES)


class DropdownItem(BaseModel):
    category: str
    value: str = Field(max_length=240)


@router.get("/dropdowns")
def list_dropdowns(book_code: BookCode = None):
    with workspace_db(book_code) as db:
        return {"fixed": fixed_lookups(), "categories": dynamic_categories(), "items": lookup_items(db)}


def write_dropdown(db, item, item_id=None):
    ensure_dropdowns(db)
    category, value = item.category, item.value.strip()
    if category not in dynamic_categories() or not value or ";" in value or value == "<None>":
        raise HTTPException(400, "Choose an editable category and enter a single value")
    db.execute("BEGIN IMMEDIATE")
    if db.execute(
        "SELECT id FROM emedix_dropdown_items WHERE category=? AND value=? AND id<>?",
        (category, value, item_id or ""),
    ).fetchone():
        raise HTTPException(409, "This option already exists")
    if item_id is None:
        item_id = uuid4().hex
        db.execute("INSERT INTO emedix_dropdown_items VALUES (?, ?, ?)", (item_id, category, value))
    elif not db.execute(
        "UPDATE emedix_dropdown_items SET category=?, value=? WHERE id=?", (category, value, item_id)
    ).rowcount:
        raise HTTPException(404, "Option not found")
    return {"id": item_id, "category": category, "value": value}


@router.post("/dropdowns", status_code=201)
def create_dropdown(item: DropdownItem, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        return write_dropdown(db, item)


@router.put("/dropdowns/{item_id}")
def update_dropdown(item_id: str, item: DropdownItem, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        return write_dropdown(db, item, item_id)


@router.delete("/dropdowns/{item_id}", status_code=204)
def delete_dropdown(item_id: str, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        ensure_dropdowns(db)
        if not db.execute("DELETE FROM emedix_dropdown_items WHERE id=?", (item_id,)).rowcount:
            raise HTTPException(404, "Option not found")
    return Response(status_code=204)


CONSULTATION_FIELDS = {"drugs", "labs", "services", "ipEntries", "carePlanItems"}


def ensure_desk(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS emedix_desk_patients (
            id TEXT PRIMARY KEY, profile TEXT NOT NULL, consultation TEXT NOT NULL DEFAULT '{}'
        )
    """)


class PatientDraft(BaseModel):
    profile: dict
    consultation: dict | None = None


def desk_patient(db, patient_id):
    row = db.execute(
        "SELECT id, profile, consultation FROM emedix_desk_patients WHERE id=?", (patient_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Patient not found")
    return {**json.loads(row["profile"]), "id": row["id"], "consultation": json.loads(row["consultation"])}


@router.get("/doctor-desk/patients")
def desk_patients(book_code: BookCode = None):
    with workspace_db(book_code) as db:
        ensure_desk(db)
        return [desk_patient(db, row["id"]) for row in db.execute("SELECT id FROM emedix_desk_patients ORDER BY rowid DESC")]


def save_patient(db, draft, patient_id=None):
    ensure_desk(db)
    db.execute("BEGIN IMMEDIATE")
    profile = dict(draft.profile)
    name = profile.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise HTTPException(400, "Enter a patient name")
    profile["name"] = name.strip()
    profile.pop("consultation", None)
    change = draft.consultation or {}
    if any(key not in CONSULTATION_FIELDS or not isinstance(value, list) for key, value in change.items()):
        raise HTTPException(400, "Invalid consultation fields")
    if patient_id is None:
        patient_id = str(profile.get("id") or uuid4().hex)
        if db.execute("SELECT 1 FROM emedix_desk_patients WHERE id=?", (patient_id,)).fetchone():
            raise HTTPException(409, "Patient ID already exists")
        db.execute(
            "INSERT INTO emedix_desk_patients (id, profile, consultation) VALUES (?, ?, ?)",
            (patient_id, json.dumps(profile, allow_nan=False), json.dumps(change, allow_nan=False)),
        )
    else:
        current = desk_patient(db, patient_id)
        db.execute(
            "UPDATE emedix_desk_patients SET profile=?, consultation=? WHERE id=?",
            (json.dumps(profile, allow_nan=False), json.dumps({**current["consultation"], **change}, allow_nan=False), patient_id),
        )
    return desk_patient(db, patient_id)


@router.post("/doctor-desk/patients", status_code=201)
def create_desk_patient(draft: PatientDraft, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        return save_patient(db, draft)


@router.put("/doctor-desk/patients/{patient_id}")
def update_desk_patient(patient_id: str, draft: PatientDraft, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        return save_patient(db, draft, patient_id)


@router.delete("/doctor-desk/patients/{patient_id}", status_code=204)
def delete_desk_patient(patient_id: str, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        ensure_desk(db)
        if not db.execute("DELETE FROM emedix_desk_patients WHERE id=?", (patient_id,)).rowcount:
            raise HTTPException(404, "Patient not found")
    return Response(status_code=204)

DESK_COLLECTIONS = {"drugGroups", "labGroups", "carePlanTemplates", "serviceFiles", "schedule"}


def ensure_collection(db, collection):
    if collection not in DESK_COLLECTIONS:
        raise HTTPException(404, "Desk collection not found")
    db.execute("""
        CREATE TABLE IF NOT EXISTS emedix_desk_entries (
            id TEXT PRIMARY KEY, collection TEXT NOT NULL, payload TEXT NOT NULL
        )
    """)


@router.get("/doctor-desk/entries/{collection}")
def desk_entries(collection: str, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        ensure_collection(db, collection)
        return [{**json.loads(row["payload"]), "id": row["id"]} for row in db.execute(
            "SELECT id, payload FROM emedix_desk_entries WHERE collection=? ORDER BY rowid", (collection,)
        )]


@router.post("/doctor-desk/entries/{collection}", status_code=201)
def create_desk_entry(collection: str, payload: dict, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        ensure_collection(db, collection)
        entry_id = uuid4().hex
        db.execute(
            "INSERT INTO emedix_desk_entries VALUES (?, ?, ?)",
            (entry_id, collection, encode_entry(payload)),
        )
        return {**payload, "id": entry_id}


def encode_entry(payload):
    encoded = json.dumps(payload, allow_nan=False)
    if len(encoded.encode()) > 8 * 1024 * 1024:
        raise HTTPException(413, "The desk entry is too large")
    return encoded


@router.put("/doctor-desk/entries/{collection}/{entry_id}")
def update_desk_entry(collection: str, entry_id: str, payload: dict, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        ensure_collection(db, collection)
        if not db.execute(
            "UPDATE emedix_desk_entries SET payload=? WHERE id=? AND collection=?",
            (encode_entry(payload), entry_id, collection),
        ).rowcount:
            raise HTTPException(404, "Desk entry not found")
        return {**payload, "id": entry_id}


@router.delete("/doctor-desk/entries/{collection}/{entry_id}", status_code=204)
def delete_desk_entry(collection: str, entry_id: str, book_code: BookCode = None):
    with workspace_db(book_code) as db:
        ensure_collection(db, collection)
        if not db.execute("DELETE FROM emedix_desk_entries WHERE id=? AND collection=?", (entry_id, collection)).rowcount:
            raise HTTPException(404, "Desk entry not found")
    return Response(status_code=204)


# Business credentials are stored in the explicitly selected financial-year book.
_DEMO_CREDENTIALS = {
    "legal": ("Firm_Profile", "Legal_Persons"),
    "registrations": ("Reg_And_License", "Renewals"),
    "print-entities": ("Print_Entity",),
    "print-formats": ("Print_Format",),
}


def initialize_credentials(db):
    # A reserved draft key records initialization per book, including empty sections.
    marker = ("__emedix_credentials__", "template_initialized")
    db.execute("BEGIN IMMEDIATE")
    add_username_columns(db)
    if db.execute(
        "SELECT 1 FROM Business_Credentials_Draft WHERE browser_id=? AND kind=?", marker
    ).fetchone():
        db.commit()
        return

    with closing(connect_existing(TEMPLATE_DB, "ro")) as template:
        for tables in _DEMO_CREDENTIALS.values():
            # Existing sections may contain user edits or intentionally removed rows.
            if any(db.execute(f'SELECT 1 FROM "{name}" LIMIT 1').fetchone() for name in tables):
                continue
            for name in tables:
                source_columns = {row["name"] for row in template.execute(f'PRAGMA table_info("{name}")')}
                columns = [row["name"] for row in db.execute(f'PRAGMA table_info("{name}")')
                           if row["name"] in source_columns and row["name"] in schema_fields()[name]]
                if not columns:
                    continue
                fields = ", ".join(f'"{column}"' for column in columns)
                placeholders = ", ".join("?" for _ in columns)
                rows = template.execute(f'SELECT {fields} FROM "{name}"').fetchall()
                for row in rows:
                    db.execute(f'INSERT INTO "{name}" ({fields}) VALUES ({placeholders})',
                               tuple(row[column] for column in columns))
    db.execute("INSERT INTO Business_Credentials_Draft (browser_id,kind,payload) VALUES (?,?,?)",
               (*marker, "true"))
    db.commit()


@contextmanager
def credentials_db(book_code, *, write=False):
    if not book_code:
        raise HTTPException(400, "Open a book first")
    try:
        with company_connection(book_code, write=True) as (_, db):
            available = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            required = {name for tables in _DEMO_CREDENTIALS.values() for name in tables}
            required.add("Business_Credentials_Draft")
            if required - available:
                raise HTTPException(409, "Business Credentials tables are unavailable in the selected book.")
            initialize_credentials(db)
            yield db
    except (FileNotFoundError, LookupError) as error:
        raise HTTPException(404, "The selected book is unavailable") from error


@router.get("/demo-credentials/{section}")
@router.get("/business-credentials/{section}")
def demo_credentials(section: str, book_code: BookCode = None):
    if section not in _DEMO_CREDENTIALS:
        raise HTTPException(404, "Demo section unavailable")
    with credentials_db(book_code) as db:
        tables = {
            name: [dict(row) for row in db.execute(f'SELECT {projection(name)} FROM "{name}"')]
            for name in _DEMO_CREDENTIALS[section]
        }
        if section == "legal" and not tables["Firm_Profile"]:
            # New books contain the credential schema, but no firm history yet.
            # Present an editable initial profile using only this book's identity.
            company = db.execute(
                "SELECT company_name, short_code FROM company_info WHERE book_code=?",
                (book_code,),
            ).fetchone()
            if company is None:
                raise HTTPException(409, "Company information is unavailable")
            tables["Firm_Profile"] = [{
                "Firm_ID": 1,
                "Firm_History_ID": 1,
                "Firm_Name": company["company_name"],
                "Firm_Short_Name": company["short_code"],
                "Legal_Current_Status": "Current",
            }]
        return {"tables": tables}


@router.put("/demo-credentials/{section}")
@router.put("/business-credentials/{section}")
def save_demo_credentials(section: str, payload: dict, book_code: BookCode = None):
    tables = payload.get("tables")
    if section not in _DEMO_CREDENTIALS or not isinstance(tables, dict) or set(tables) - set(_DEMO_CREDENTIALS[section]):
        raise HTTPException(400, "Invalid demo credentials section")
    with credentials_db(book_code, write=True) as db:
        db.execute("BEGIN IMMEDIATE")
        for table, records in tables.items():
            schema = db.execute(f'PRAGMA table_info("{table}")').fetchall()
            allowed = set(schema_fields()[table])
            keys = [row["name"] for row in schema if row["pk"]]
            for record in records:
                if not isinstance(record, dict) or set(record) - allowed or not all(key in record for key in keys):
                    raise HTTPException(400, "Invalid demo credentials record")
                columns = ", ".join(f'"{key}"' for key in record)
                values = ", ".join("?" for _ in record)
                updates = ", ".join(f'"{key}"=excluded."{key}"' for key in record if key not in keys)
                conflict = "DO UPDATE SET " + updates if updates else "DO NOTHING"
                db.execute(f'INSERT INTO "{table}" ({columns}) VALUES ({values}) ON CONFLICT {conflict}', tuple(record.values()))
        if section == "print-entities":
            db.executemany("DELETE FROM Print_Entity WHERE Print_Entity_ID=?",
                           [(key,) for key in payload.get("delete_entities", [])])
    return demo_credentials(section, book_code)


@router.get("/demo-credentials/drafts/{browser}")
@router.get("/business-credentials/drafts/{browser}")
def demo_credentials_drafts(browser: str, book_code: BookCode = None):
    with credentials_db(book_code) as db:
        return {row["kind"]: json.loads(row["payload"]) for row in db.execute(
            "SELECT kind, payload FROM Business_Credentials_Draft WHERE browser_id=?", (browser,)
        )}


@router.put("/demo-credentials/drafts/{browser}/{kind}")
@router.put("/business-credentials/drafts/{browser}/{kind}")
def save_demo_credentials_draft(browser: str, kind: str, payload: dict, book_code: BookCode = None):
    with credentials_db(book_code, write=True) as db:
        db.execute(
            "INSERT INTO Business_Credentials_Draft (browser_id,kind,payload) VALUES (?,?,?) "
            "ON CONFLICT(browser_id,kind) DO UPDATE SET payload=excluded.payload",
            (browser, kind, encode_entry(payload.get("draft"))),
        )
    return {"saved": True}
