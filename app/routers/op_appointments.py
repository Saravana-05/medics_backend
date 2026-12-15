import json
import re
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, ValidationError

from app.services.book_service import company_connection, resolve_active_code
from app.routers import slot_settings_store

_request_book = ContextVar("appointment_book", default=None)


async def bind_book(book_code: str | None = Header(default=None, alias="X-Book-Code")):
    token = _request_book.set(book_code)
    try:
        yield
    finally:
        _request_book.reset(token)


router = APIRouter(
    prefix="/api/v1/op-appointments", tags=["OP Appointments"], dependencies=[Depends(bind_book)],
)


@contextmanager
def appointment_database(mode):
    try:
        code = resolve_active_code(_request_book.get())
        with company_connection(code, write=mode == "rw") as (_, db):
            yield db
    except LookupError as error:
        raise HTTPException(409, "Open a book to use OP Appointments.") from error


@router.get("/workbook")
def imported_workbook():
    try:
        with appointment_database("ro") as db:
            rows = db.execute(
                "SELECT id, source_sheet, source_range, source_values FROM apponitment ORDER BY id"
            ).fetchall()
        return {
            "rows": [
                {"id": row_id, "sheet": sheet, "range": cell_range, "cells": json.loads(values)}
                for row_id, sheet, cell_range, values in (row.values() for row in rows)
            ]
        }
    except (OSError, sqlite3.Error, ValueError) as error:
        raise HTTPException(503, "Imported workbook data is unavailable.") from error


_SLOT_TEMPLATES = json.loads(Path(__file__).with_name("op_slot_templates.json").read_text(encoding="utf-8"))


@router.get("/slots")
def appointment_slots(doctor: str, appointment_date: date):
    if doctor not in _SLOT_TEMPLATES["doctors"]:
        raise HTTPException(404, "Doctor schedule is unavailable.")
    if doctor == "Dr. Anand":
        slots = _SLOT_TEMPLATES["anand"]
    else:
        slots = []
        for token in range(1, 31):
            minutes = 9 * 60 + (token - 1) * 15
            hour, minute = divmod(minutes, 60)
            status = "break" if 17 <= token <= 20 else "buffer" if token in (12, 16, 24, 28) else "free"
            slots.append({
                "token": token,
                "time": f"{hour % 12 or 12:02d}:{minute:02d}{'PM' if hour >= 12 else 'AM'}",
                "status": status,
                "statusLabel": status.title(),
                "patient": "",
                "session": "Session 1" if token <= 16 else "Session 2" if token >= 21 else "",
            })
    assigned = False
    try:
        with appointment_database("ro") as db:
            if dated_tables_exist(db):
                assignment = db.execute(
                    "SELECT id FROM op_dated_structures WHERE doctor = ? AND appointment_date = ?",
                    (doctor, appointment_date.isoformat()),
                ).fetchone()
                if assignment:
                    assigned = True
                    slots = [
                        {"token": token, "time": time, "status": status, "statusLabel": status.title(),
                         "patient": "", "session": session}
                        for token, time, status, session in (row.values() for row in db.execute(
                            "SELECT token, slot_time, status, session FROM op_dated_slots WHERE assignment_id = ? ORDER BY token",
                            (assignment[0],),
                        ))
                    ]
            table_exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'op_appointment_bookings'"
            ).fetchone()
            columns = {row[1] for row in db.execute("PRAGMA table_info(op_appointment_bookings)")}
            contact_column = "contact_json" if "contact_json" in columns else "'{}'"
            bookings = db.execute(
                f"SELECT id, token, slot_time, patient_name, {contact_column} FROM op_appointment_bookings "
                "WHERE doctor = ? AND appointment_date = ? AND cancelled_at IS NULL",
                (doctor, appointment_date.isoformat()),
            ).fetchall() if table_exists else []
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Appointment bookings are unavailable.") from error

    slots_by_token = {slot["token"]: slot for slot in slots}
    for booking_id, token, slot_time, patient_name, contact_json in (row.values() for row in bookings):
        slots_by_token[token] = {
            **slots_by_token.get(token, {}), "token": token, "time": slot_time,
            "status": "booked", "statusLabel": "Booked", "patient": patient_name,
            "bookingId": booking_id,
            "contact": json.loads(contact_json),
        }
    return {"doctor": doctor, "date": appointment_date, "slots": list(slots_by_token.values()),
            "source": "assigned+bookings" if assigned else "demo+bookings"}


_BOOKINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS op_appointment_bookings (
    id TEXT PRIMARY KEY,
    doctor TEXT NOT NULL,
    appointment_date TEXT NOT NULL,
    token INTEGER NOT NULL,
    slot_time TEXT NOT NULL,
    patient_name TEXT NOT NULL,
    cancelled_at TEXT
)
"""
_ACTIVE_SLOT_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS op_appointment_active_slot
ON op_appointment_bookings(doctor, appointment_date, token)
WHERE cancelled_at IS NULL
"""


class BookingContact(BaseModel):
    phone: str = Field(default="", max_length=100)
    messageType: str = Field(default="", max_length=32)
    address: str = Field(default="", max_length=2000)


class SaveBooking(BaseModel):
    contact: BookingContact | None = None
    booking_id: str | None = None
    doctor: str
    appointment_date: date
    token: int = Field(gt=0, le=1440)
    slot_time: str = Field(min_length=1, max_length=32)
    patient_name: str = Field(min_length=1, max_length=250)


class CancelBooking(BaseModel):
    booking_id: str | None = None


@router.post("/bookings")
def save_booking(booking: SaveBooking):
    if booking.doctor not in _SLOT_TEMPLATES["doctors"]:
        raise HTTPException(404, "Doctor schedule is unavailable.")
    patient = booking.patient_name.strip()
    if not patient:
        raise HTTPException(422, "Select a patient before saving.")
    booking_id = booking.booking_id or uuid4().hex
    parameters = (booking.doctor, booking.appointment_date.isoformat(), booking.token,
                  booking.slot_time, patient, booking_id)
    try:
        with appointment_database("rw") as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(_BOOKINGS_SCHEMA)
            db.execute(_ACTIVE_SLOT_INDEX)
            if booking.contact is not None:
                columns = {row[1] for row in db.execute("PRAGMA table_info(op_appointment_bookings)")}
                if "contact_json" not in columns:
                    db.execute("ALTER TABLE op_appointment_bookings ADD COLUMN contact_json TEXT NOT NULL DEFAULT '{}'")
            if booking.booking_id:
                result = db.execute(
                    "UPDATE op_appointment_bookings SET doctor = ?, appointment_date = ?, "
                    "token = ?, slot_time = ?, patient_name = ? WHERE id = ? AND cancelled_at IS NULL",
                    parameters,
                )
                if not result.rowcount:
                    raise HTTPException(404, "Active appointment not found.")
            else:
                db.execute(
                    "INSERT INTO op_appointment_bookings "
                    "(doctor, appointment_date, token, slot_time, patient_name, id) VALUES (?, ?, ?, ?, ?, ?)",
                    parameters,
                )
            if booking.contact is not None:
                db.execute("UPDATE op_appointment_bookings SET contact_json = ? WHERE id = ?",
                           (booking.contact.model_dump_json(), booking_id))
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "This appointment slot is already booked.") from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Unable to save the appointment.") from error
    return {"bookingId": booking_id, "status": "booked"}


@router.post("/bookings/cancel")
def cancel_booking(booking: CancelBooking):
    if not booking.booking_id:
        return {"status": "draft_discarded"}
    try:
        with appointment_database("rw") as db:
            db.execute(
                "UPDATE op_appointment_bookings SET cancelled_at = COALESCE(cancelled_at, CURRENT_TIMESTAMP) "
                "WHERE id = ?",
                (booking.booking_id,),
            )
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Unable to cancel the appointment.") from error
    return {"status": "cancelled"}


_CHECKUPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS op_preliminary_checkups (
    doctor TEXT NOT NULL,
    appointment_date TEXT NOT NULL,
    token INTEGER NOT NULL,
    patient_key TEXT NOT NULL,
    record_json TEXT NOT NULL,
    PRIMARY KEY (doctor, appointment_date, token, patient_key)
)
"""


class CheckupRequest(BaseModel):
    doctor: str
    appointment_date: date
    token: int = Field(gt=0)
    patient: str = Field(min_length=1, max_length=250)
    medic_staff: str = Field(min_length=1, max_length=100)
    checkup_time: str = Field(min_length=1, max_length=32)
    reported_how: str = Field(default="", max_length=32)
    prelim: dict


def checkup_patient_key(slot):
    return f"booking:{slot['bookingId']}" if slot.get("bookingId") else f"patient:{slot['patient']}"


@router.get("/checkups/options")
def preliminary_checkup_options():
    return {
        "doctors": _SLOT_TEMPLATES["doctors"],
        "medic_staff": ["Sr. Usha", "Sr. Priya", "Sr. Angeline", "Sr. Rebecca"],
    }


@router.get("/checkups")
def preliminary_checkups(doctor: str, appointment_date: date):
    schedule = appointment_slots(doctor, appointment_date)
    try:
        with appointment_database("ro") as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'op_preliminary_checkups'"
            ).fetchone()
            records = db.execute(
                "SELECT token, patient_key, record_json FROM op_preliminary_checkups "
                "WHERE doctor = ? AND appointment_date = ?",
                (doctor, appointment_date.isoformat()),
            ).fetchall() if exists else []
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Preliminary checkups are unavailable.") from error
    by_slot = {(token, patient_key): json.loads(record) for token, patient_key, record in (row.values() for row in records)}
    schedule["slots"] = [
        {**slot, "checkup": by_slot.get((slot["token"], checkup_patient_key(slot)))}
        for slot in schedule["slots"]
    ]
    return schedule


def write_checkup(request: CheckupRequest, *, update: bool):
    schedule = appointment_slots(request.doctor, request.appointment_date)
    slot = next((item for item in schedule["slots"] if item["token"] == request.token), None)
    if not slot or not slot["patient"] or slot["patient"] != request.patient:
        raise HTTPException(404, "The selected appointment is unavailable.")
    key = (request.doctor, request.appointment_date.isoformat(), request.token, checkup_patient_key(slot))
    record = request.model_dump(exclude={"doctor", "appointment_date", "token", "patient"})
    value = json.dumps(record)
    try:
        with appointment_database("rw") as db:
            db.execute(_CHECKUPS_SCHEMA)
            if update:
                result = db.execute(
                    "UPDATE op_preliminary_checkups SET record_json = ? "
                    "WHERE doctor = ? AND appointment_date = ? AND token = ? AND patient_key = ?",
                    (value, *key),
                )
                if result.rowcount == 0:
                    raise HTTPException(404, "Preliminary checkup not found.")
            else:
                db.execute(
                    "INSERT INTO op_preliminary_checkups "
                    "(doctor, appointment_date, token, patient_key, record_json) VALUES (?, ?, ?, ?, ?)",
                    (*key, value),
                )
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "A checkup already exists. Reload it before modifying.") from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Unable to save the preliminary checkup.") from error
    return record


@router.post("/checkups", status_code=201)
def create_preliminary_checkup(request: CheckupRequest):
    return write_checkup(request, update=False)


@router.put("/checkups")
def update_preliminary_checkup(request: CheckupRequest):
    return write_checkup(request, update=True)


@router.get("/checkups/history")
def preliminary_checkup_history(doctor: str, appointment_date: date, token: int):
    schedule = preliminary_checkups(doctor, appointment_date)
    slot = next((item for item in schedule["slots"] if item["token"] == token and item["patient"]), None)
    if slot is None:
        raise HTTPException(404, "The selected appointment is unavailable.")
    patient = slot["patient"]
    checkup_contact = (slot["checkup"] or {}).get("prelim", {}).get("contact", {})
    phone = (checkup_contact.get("phone") or slot.get("contact", {}).get("phone") or "").strip()
    selected_key = (doctor, appointment_date.isoformat(), token, checkup_patient_key(slot))

    try:
        with appointment_database("ro") as db:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE name IN ('op_preliminary_checkups', 'op_appointment_bookings')"
            )}
            if "op_preliminary_checkups" not in tables:
                return {"patient": patient, "entries": []}
            booking_keys = []
            if "op_appointment_bookings" in tables:
                booking_keys = [f"booking:{row[0]}" for row in db.execute(
                    "SELECT id FROM op_appointment_bookings WHERE patient_name = ?", (patient,)
                )]
            records = db.execute(
                "SELECT doctor, appointment_date, token, patient_key, record_json FROM op_preliminary_checkups "
                "WHERE appointment_date <= ? ORDER BY appointment_date DESC, token DESC",
                (appointment_date.isoformat(),),
            ).fetchall()
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Previous information is unavailable.") from error

    patient_keys = {f"patient:{patient}", *booking_keys}
    entries = []
    for seen_by, day, slot_token, patient_key, record_json in (row.values() for row in records):
        if patient_key not in patient_keys:
            continue
        record = json.loads(record_json)
        prelim = record.get("prelim", {})
        contact = prelim.get("contact", {})
        is_selected = (seen_by, day, slot_token, patient_key) == selected_key
        if not is_selected and (not phone or (contact.get("phone") or "").strip() != phone):
            continue
        vitals = {key: value["value"] for key, value in prelim.get("vitals", {}).items()
                  if isinstance(value, dict) and value.get("checked") and value.get("value")}
        entries.append({
            "id": f"{day}:{seen_by}:{slot_token}",
            "token": slot_token,
            "date": day,
            "time": record.get("checkup_time"),
            "module": "OP Preliminary Checkup",
            "report": prelim.get("observation"),
            "complaint": prelim.get("complaint"),
            "vitals": vitals,
            "seen_by": seen_by,
            "next_visit": None,
        })
    return {"patient": patient, "entries": entries}


class SlotTimingRequest(BaseModel):
    start: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    end: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    duration: int = Field(gt=0, le=1440)


class SlotStructureRequest(SlotTimingRequest):
    id: str = Field(min_length=1, max_length=100, pattern=r"^(?:seed|structure)-[a-zA-Z0-9-]+$")
    doctor: str = Field(min_length=1, max_length=100)
    days: list[str] = Field(min_length=1, max_length=7)
    slots: list[dict] = Field(min_length=1, max_length=1440)
    sessions: list[dict] = Field(max_length=5)


class SlotOperationsRequest(BaseModel):
    reportedDuration: str | None = Field(default=None, pattern=r"^[0-9]{2}:[0-5][0-9]:[0-5][0-9]$")
    reminders: list[str] | None = Field(default=None, min_length=5, max_length=5)
    messages: list[str] | None = Field(default=None, min_length=5, max_length=5)
    patientAppEnabled: bool | None = None


@router.get("/slot-structures")
def slot_structures():
    try:
        with appointment_database("ro") as db:
            return slot_settings_store.read_settings(db)
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Slot settings are unavailable.") from error


def save_slot_setting(write, *args, **kwargs):
    try:
        with appointment_database("rw") as db:
            with slot_settings_store.settings_transaction(db):
                write(db, *args, **kwargs)
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "The structure conflicts with existing slot data.") from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Unable to save slot settings.") from error


_NEW_SLOT_STRUCTURE_KEY = "new_structure_defaults"
_NEW_SLOT_STRUCTURE_DEFAULTS = {
    "doctor": "",
    "days": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"],
    "start": "09:00",
    "end": "21:00",
    "duration": 6,
}


@router.get("/slot-structures/options")
def new_slot_structure_options():
    options = slot_structures()
    return {
        "doctors": _SLOT_TEMPLATES["doctors"],
        "defaults": options["operations"].get(_NEW_SLOT_STRUCTURE_KEY, _NEW_SLOT_STRUCTURE_DEFAULTS),
    }


@router.post("/slot-structures/generate")
def generate_slot_structure(timing: SlotTimingRequest):
    start_hour, start_minute = map(int, timing.start.split(":"))
    end_hour, end_minute = map(int, timing.end.split(":"))
    start = start_hour * 60 + start_minute
    end = end_hour * 60 + end_minute
    count = (end - start) // timing.duration
    if count < 1:
        raise HTTPException(422, "Enter a time range that fits at least one full slot.")
    slots = []
    for index in range(count):
        hour, minute = divmod(start + index * timing.duration, 60)
        suffix = "AM" if hour < 12 else "PM"
        slots.append({
            "token": index + 1,
            "time": f"{hour % 12 or 12:02d}:{minute:02d} {suffix}",
            "status": "free",
            "patient": "",
            "session": "",
        })
    return {"totalSlots": count, "slots": slots}


class DraftSlot(BaseModel):
    token: int = Field(gt=0, le=1440)
    time: str = Field(min_length=1, max_length=32)
    status: str = Field(pattern=r"^(free|break|buffer)$")
    patient: str = Field(default="", max_length=250)
    session: str = Field(default="", max_length=16)


class DraftSlots(BaseModel):
    slots: list[DraftSlot] = Field(min_length=1, max_length=1440)


class DraftSession(BaseModel):
    session: int = Field(ge=1, le=5)
    from_token: int = Field(alias="from", gt=0, le=1440)
    to_token: int = Field(alias="to", gt=0, le=1440)


class DraftSessionRequest(DraftSlots):
    sessions: list[DraftSession] = Field(max_length=5)
    session: int = Field(ge=1, le=5)
    selection: DraftSession | None = None


def draft_slot_result(slots):
    return {
        "slots": slots,
        "totalSlots": len(slots),
        "breakSlots": sum(slot.status == "break" for slot in slots),
        "bufferSlots": sum(slot.status == "buffer" for slot in slots),
        "availableSlots": sum(slot.status == "free" for slot in slots),
    }


@router.post("/slot-structures/confirm/{kind}")
def confirm_draft_slots(kind: str, draft: DraftSlots):
    if kind not in {"break", "buffer"}:
        raise HTTPException(404, "Unknown slot type.")
    return draft_slot_result(draft.slots)


@router.post("/slot-structures/session")
def change_draft_session(draft: DraftSessionRequest):
    sessions = [session for session in draft.sessions if session.session != draft.session]
    if draft.selection:
        if draft.selection.session != draft.session:
            raise HTTPException(422, "The selected session does not match.")
        sessions.append(draft.selection)
    tokens = {slot.token for slot in draft.slots}
    assignments = {}
    for session in sessions:
        if session.from_token > session.to_token or {session.from_token, session.to_token} - tokens:
            raise HTTPException(422, "Select a valid From Slot and To Slot.")
        for token in range(session.from_token, session.to_token + 1):
            if token in assignments:
                raise HTTPException(422, "Session ranges cannot overlap.")
            assignments[token] = f"Session {session.session}"
    slots = [slot.model_copy(update={"session": assignments.get(slot.token, "")}) for slot in draft.slots]
    return {**draft_slot_result(slots), "sessions": [session.model_dump(by_alias=True) for session in sessions]}


@router.post("/slot-structures", status_code=201)
def create_slot_structure(structure: SlotStructureRequest):
    save_slot_setting(slot_settings_store.write_structure, structure.id, structure.model_dump(), create=True)
    return structure


@router.put("/slot-structures/{structure_id}")
def update_slot_structure(structure_id: str, structure: SlotStructureRequest):
    if structure_id != structure.id:
        raise HTTPException(400, "Slot structure ID does not match.")
    save_slot_setting(slot_settings_store.write_structure, structure.id, structure.model_dump())
    return structure


@router.delete("/slot-structures/{structure_id}", status_code=204)
def delete_slot_structure(structure_id: str):
    if not structure_id.startswith(("seed-", "structure-")):
        raise HTTPException(404, "Slot structure not found.")
    save_slot_setting(slot_settings_store.write_structure, structure_id, None)


@router.get("/slot-operations")
def get_slot_operations():
    stored = slot_structures()["operations"]
    return {
        "reportedDuration": stored.get("reportedDuration", "00:15:00"),
        "reminders": stored.get("reminders", ["00:00:01", "07:00:00", "00:01:00", "00:30:00", "00:00:01"]),
        "messages": stored.get("messages", ["", "", "", "", ""]),
        "patientAppEnabled": stored.get("patientAppEnabled", True),
    }


@router.put("/slot-operations")
def update_slot_operations(request: SlotOperationsRequest):
    values = request.model_dump(exclude_none=True)
    if request.reminders and any(not re.fullmatch(r"[0-9]{2}:[0-5][0-9]:[0-5][0-9]", value) for value in request.reminders):
        raise HTTPException(422, "Use HH:MM:SS for reminder times.")
    if request.messages and any(len(value) > 250 for value in request.messages):
        raise HTTPException(422, "Reminder messages must be 250 characters or fewer.")
    save_slot_setting(slot_settings_store.write_operations, values)
    return values


_DATED_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS op_dated_structures (
        id INTEGER PRIMARY KEY,
        doctor TEXT NOT NULL,
        appointment_date TEXT NOT NULL,
        structure_id TEXT NOT NULL,
        UNIQUE (doctor, appointment_date)
    )""",
    """CREATE TABLE IF NOT EXISTS op_dated_options (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        auto_create INTEGER NOT NULL CHECK (auto_create IN (0, 1))
    )""",
    """CREATE TABLE IF NOT EXISTS op_dated_slots (
        assignment_id INTEGER NOT NULL REFERENCES op_dated_structures(id) ON DELETE CASCADE,
        token INTEGER NOT NULL,
        slot_time TEXT NOT NULL,
        status TEXT NOT NULL,
        session TEXT NOT NULL,
        PRIMARY KEY (assignment_id, token)
    )""",
)


def dated_tables_exist(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'op_dated_structures'").fetchone()


def initialize_dated_structures(db):
    for statement in _DATED_SCHEMA:
        db.execute(statement)


_WORKING_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


class DateStructureSelection(BaseModel):
    doctor: str
    structure: SlotStructureRequest


class DateStructureRequest(DateStructureSelection):
    dates: list[date] = Field(min_length=1, max_length=366)


class DatePreviewRequest(DateStructureSelection):
    from_date: date
    days: int = Field(ge=1, le=366)


class DateOptionsRequest(BaseModel):
    autoCreate: bool


def resolve_date_structure(db, request):
    if request.doctor not in _SLOT_TEMPLATES["doctors"]:
        raise HTTPException(404, "Doctor schedule is unavailable.")
    settings = slot_settings_store.read_settings(db)
    structure_id = request.structure.id
    structure = next((item for item in settings["structures"] if item["id"] == structure_id), None)
    if structure is None:
        if not structure_id.startswith("seed-") or structure_id in settings["deletedIds"]:
            raise HTTPException(404, "Slot structure is unavailable.")
        structure = request.structure.model_dump()
    if structure["doctor"] not in {request.doctor, "<ALL>"}:
        raise HTTPException(422, "Select a structure for this doctor.")
    working_days = set(structure["days"]) & set(_WORKING_DAYS)
    if not working_days:
        raise HTTPException(422, "Select at least one valid working day.")
    try:
        slots = [DraftSlot.model_validate(slot) for slot in structure["slots"]]
    except ValidationError as error:
        raise HTTPException(422, "Regenerate the structure before assigning its dates.") from error
    return structure_id, working_days, slots


@router.get("/dated-structures/options")
def get_dated_options():
    try:
        with appointment_database("ro") as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='op_dated_options'"
            ).fetchone()
            row = db.execute("SELECT auto_create FROM op_dated_options WHERE id = 1").fetchone() if exists else None
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Date options are unavailable.") from error
    return {"autoCreate": bool(row[0]) if row else True}


@router.put("/dated-structures/options")
def save_dated_options(request: DateOptionsRequest):
    try:
        with appointment_database("rw") as db:
            initialize_dated_structures(db)
            db.execute(
                "INSERT INTO op_dated_options (id, auto_create) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET auto_create=excluded.auto_create",
                (request.autoCreate,),
            )
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Unable to save date options.") from error
    return request


@router.post("/dated-structures/preview")
def preview_dated_structures(request: DatePreviewRequest):
    try:
        with appointment_database("ro") as db:
            structure_id, working_days, slots = resolve_date_structure(db, request)
            dates = []
            for offset in range(request.days * 7):
                day = request.from_date + timedelta(days=offset)
                if _WORKING_DAYS[day.weekday()] in working_days:
                    dates.append(day.isoformat())
                if len(dates) == request.days:
                    break
            rows = db.execute(
                "SELECT id, appointment_date, structure_id FROM op_dated_structures "
                "WHERE doctor = ? AND appointment_date BETWEEN ? AND ?",
                (request.doctor, dates[0], dates[-1]),
            ).fetchall() if dated_tables_exist(db) else []
    except OverflowError as error:
        raise HTTPException(422, "The requested date range is out of bounds.") from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Unable to generate the date preview.") from error
    assigned = {day: {"id": key, "doctor": request.doctor, "date": day, "structureId": saved_id}
                for key, day, saved_id in (row.values() for row in rows)}
    return {
        "dates": [{"date": day, "doctor": request.doctor, "structureId": structure_id,
                   "assignment": assigned.get(day)} for day in dates],
        "slots": slots,
        "assignments": list(assigned.values()),
    }


@router.get("/dated-structures")
def list_dated_structures(from_date: date):
    try:
        with appointment_database("ro") as db:
            rows = db.execute(
                "SELECT id, doctor, appointment_date, structure_id FROM op_dated_structures "
                "WHERE appointment_date >= ? ORDER BY appointment_date, doctor",
                (from_date.isoformat(),),
            ).fetchall() if dated_tables_exist(db) else []
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Saved date assignments are unavailable.") from error
    return {"assignments": [
        {"id": row[0], "doctor": row[1], "date": row[2], "structureId": row[3]} for row in rows
    ]}


@router.post("/dated-structures", status_code=201)
def create_dated_structures(request: DateStructureRequest):
    if request.doctor not in _SLOT_TEMPLATES["doctors"]:
        raise HTTPException(404, "Doctor schedule is unavailable.")
    created = []
    try:
        with appointment_database("rw") as db:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            initialize_dated_structures(db)
            structure_id, working_days, slots = resolve_date_structure(db, request)
            for day in sorted(set(request.dates)):
                if _WORKING_DAYS[day.weekday()] not in working_days:
                    raise HTTPException(422, f"{day.isoformat()} is outside the structure's working days.")
                key = (request.doctor, day.isoformat())
                previous = db.execute(
                    "SELECT id, structure_id FROM op_dated_structures WHERE doctor = ? AND appointment_date = ?", key
                ).fetchone()
                if previous and previous[1] != structure_id:
                    raise HTTPException(409, f"A different structure is already assigned to {day.isoformat()}.")
                if previous:
                    assignment_id = previous[0]
                else:
                    assignment_id = db.execute(
                        "INSERT INTO op_dated_structures (doctor, appointment_date, structure_id) VALUES (?, ?, ?)",
                        (*key, structure_id),
                    ).lastrowid
                    db.executemany(
                        "INSERT INTO op_dated_slots (assignment_id, token, slot_time, status, session) VALUES (?, ?, ?, ?, ?)",
                        [(assignment_id, slot.token, slot.time, slot.status, slot.session) for slot in slots],
                    )
                created.append({"id": assignment_id, "doctor": request.doctor, "date": day.isoformat(), "structureId": structure_id})
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "The assignment contains conflicting slots.") from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, "Unable to save the date structures.") from error
    return {"assignments": created}
