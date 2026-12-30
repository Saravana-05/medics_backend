"""Book-scoped shift, day and financial-year closure."""
from datetime import date, timedelta
import json
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from app.services.financial_period import normalize_period
from app.routers.restore import authorized, call, active_code
from app.services import book_service as books

router = APIRouter(prefix="/api/v1/books/day-closure", tags=["Day Closure"])
TRANSACTED = 'Transaction has been made for the current Shift/Date. Cannot opt "Previous" at this level.'


def book_settings(db):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='book_settings'").fetchone():
        return {}
    row = db.execute("SELECT settings FROM book_settings WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def truth(value):
    return str(value).strip().lower() in {"1", "true", "yes"}


def year_bounds(year):
    start = int(year[:4])
    return date(start, 4, 1), date(start + 1, 3, 31)


def has_transactions(db, current):
    # Existing transactional records have dates but no persisted shift identifier.
    # Conservatively prevent rollback for a date with recorded activity.
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    for table in ("op_appointment_bookings", "op_preliminary_checkups"):
        if table in tables and db.execute(
            f'SELECT 1 FROM "{table}" WHERE appointment_date=? LIMIT 1', (current.isoformat(),)
        ).fetchone():
            return True
    if "emedix_desk_patients" in tables:
        for row in db.execute("SELECT profile FROM emedix_desk_patients"):
            profile = json.loads(row[0])
            value = str(profile.get("docDate") or "")
            if value[:10] in {current.isoformat(), current.strftime("%d/%m/%Y")}:
                return True
    return False


def state(book, db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(company_info)")}
    for column, definition in (
        ("current_date", "TEXT"),
        ("current_shift", "INTEGER NOT NULL DEFAULT 1"),
        ("free_dayclose", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if column not in columns:
            db.execute(f"ALTER TABLE company_info ADD COLUMN {column} {definition}")
    settings = book_settings(db)
    row = db.execute("SELECT * FROM company_info WHERE book_code=?", (book["book_code"],)).fetchone()
    if not row:
        raise ValueError("Book information is unavailable")
    begin, end = year_bounds(book["financial_year"])
    if row["current_date"]:
        current = date.fromisoformat(row["current_date"])
    else:
        initial = row.get("start_date") or settings.get("start_date")
        current = date.fromisoformat(initial) if initial else date.today()
        current = max(begin, min(end, current))
        free = truth(settings.get("free_dayclose", row["free_dayclose"]))
        db.execute("UPDATE company_info SET current_date=?, free_dayclose=? WHERE book_code=?",
                   (current.isoformat(), int(free), book["book_code"]))
    shifts = int(row.get("shifts_defined") or settings.get("number_of_shifts") or 1)
    shift = int(row["current_shift"])
    if not 1 <= shift <= shifts <= 5 or not begin <= current <= end:
        raise ValueError("Invalid closure state for the selected financial year")
    operation = "shift" if shift < shifts else "year" if current == end else "day"
    return {
        "book_code": book["book_code"], "company_name": book["company_name"],
        "financial_year": book["financial_year"], "current_date": current.isoformat(),
        "current_shift": shift, "shifts_defined": shifts,
        "free_dayclose": truth(row["free_dayclose"]) or truth(settings.get("free_dayclose")),
        "transacted": has_transactions(db, current), "operation": operation,
        "previous_allowed": shift > 1 or current > begin,
        # START: DAY_CLOSURE_SETTINGS_REMOVABLE
        **({"transacted": True} if settings.get("day_closure_test_transaction_date") == current.isoformat() else {}),
        # END: DAY_CLOSURE_SETTINGS_REMOVABLE
    }


def get_state(code):
    with books._active_lock, books.company_connection(code, write=True) as (book, db):
        db.execute("BEGIN IMMEDIATE")
        return state(book, db)


class ClosureRequest(BaseModel):
    book_code: str
    direction: Literal["previous", "next"]
    current_date: date
    current_shift: int


def advance(request, token):
    with books._active_lock, books.company_connection(request.book_code, write=True) as (book, db):
        db.execute("BEGIN IMMEDIATE")
        before = state(book, db)
        if not before["free_dayclose"]:
            authorized(token)
        if before["current_date"] != request.current_date.isoformat() or before["current_shift"] != request.current_shift:
            raise HTTPException(409, "Closure state changed. Reopen Day Closure.")
        current, shift = request.current_date, request.current_shift
        if request.direction == "previous":
            if before["transacted"]:
                raise HTTPException(409, TRANSACTED)
            if not before["previous_allowed"]:
                raise HTTPException(409, "Cannot go before the financial year start.")
            if shift > 1:
                shift -= 1
            else:
                current -= timedelta(days=1)
                shift = before["shifts_defined"]
        elif before["operation"] == "shift":
            shift += 1
        elif before["operation"] == "day":
            current += timedelta(days=1)
            shift = 1
        else:
            # Financial years are separate books. Use the matching next-year book
            # or create it through the existing book workflow.
            next_date = current + timedelta(days=1)
            next_year = normalize_period(f"{next_date.year}-{next_date.year + 1}")
            normalized = " ".join(book["company_name"].split()).casefold()
            target = next((row for row in books.list_books()
                           if row["financial_year"] == next_year and
                           " ".join(row["company_name"].split()).casefold() == normalized), None)
            if target is None:
                settings = book_settings(db)
                settings.update(from_date=next_date.isoformat(), to_date=date(next_date.year + 1, 3, 31).isoformat(),
                                start_date=next_date.isoformat(), number_of_shifts=before["shifts_defined"],
                                free_dayclose=before["free_dayclose"])
                target = books.create_book(next_year, book["company_name"], book["book_code"].rsplit("-", 1)[1],
                                           next_date.isoformat(), settings=settings)
            next_state = get_state(target["book_code"])
            if next_state["current_date"] != next_date.isoformat() or next_state["current_shift"] != 1:
                raise HTTPException(409, "The next financial-year book has already progressed.")
            return next_state
        db.execute("UPDATE company_info SET current_date=?, current_shift=? WHERE book_code=?",
                   (current.isoformat(), shift, request.book_code))
        return state(book, db)


@router.get("")
def closure_state(x_book_code: str = Header(default="")):
    return call(get_state, active_code(x_book_code, x_book_code))


@router.post("")
def close_period(request: ClosureRequest, x_book_code: str = Header(default=""),
                 x_restore_token: str = Header(default="")):
    active_code(request.book_code, x_book_code)
    return call(advance, request, x_restore_token)



# START: DAY_CLOSURE_SETTINGS_REMOVABLE
class ClosureSettingsRequest(BaseModel):
    book_code: str
    shifts_defined: int
    current_date: date
    current_shift: int
    transacted: bool
    free_dayclose: bool


def update_closure_settings(request, token):
    with books._active_lock, books.company_connection(request.book_code, write=True) as (book, db):
        db.execute("BEGIN IMMEDIATE")
        before = state(book, db)
        if not before["free_dayclose"]:
            authorized(token)
        begin, end = year_bounds(book["financial_year"])
        if not 2000 <= request.current_date.year <= 2099 or not begin <= request.current_date <= end:
            raise HTTPException(400, "Current Date must be within the active financial year (2000–2099).")
        if not 1 <= request.current_shift <= request.shifts_defined <= 5:
            raise HTTPException(400, "Invalid shift settings.")
        settings = book_settings(db)
        settings.update(number_of_shifts=request.shifts_defined, free_dayclose=request.free_dayclose)
        if request.transacted:
            settings["day_closure_test_transaction_date"] = request.current_date.isoformat()
        else:
            settings.pop("day_closure_test_transaction_date", None)
        db.execute("CREATE TABLE IF NOT EXISTS book_settings (id INTEGER PRIMARY KEY, settings TEXT NOT NULL)")
        db.execute("INSERT INTO book_settings (id, settings) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET settings=excluded.settings",
                   (json.dumps(settings),))
        db.execute("UPDATE company_info SET current_date=?, current_shift=?, free_dayclose=? WHERE book_code=?",
                   (request.current_date.isoformat(), request.current_shift, int(request.free_dayclose), request.book_code))
        columns = {row["name"] for row in db.execute("PRAGMA table_info(company_info)")}
        if "shifts_defined" in columns:
            db.execute("UPDATE company_info SET shifts_defined=? WHERE book_code=?", (request.shifts_defined, request.book_code))
        return state(book, db)


@router.put("/settings")
def closure_settings(request: ClosureSettingsRequest, x_book_code: str = Header(default=""),
                     x_restore_token: str = Header(default="")):
    active_code(request.book_code, x_book_code)
    return call(update_closure_settings, request, x_restore_token)
# END: DAY_CLOSURE_SETTINGS_REMOVABLE
