import json
from contextlib import contextmanager

_SCHEMA = (
    """CREATE TABLE op_slot_structures (
        structure_id TEXT PRIMARY KEY, doctor TEXT, start_time TEXT, end_time TEXT,
        duration_minutes INTEGER, deleted INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE op_slot_weekdays (
        structure_id TEXT NOT NULL REFERENCES op_slot_structures(structure_id) ON DELETE CASCADE,
        position INTEGER NOT NULL, weekday TEXT NOT NULL, PRIMARY KEY (structure_id, position)
    )""",
    """CREATE TABLE op_slot_details (
        structure_id TEXT NOT NULL REFERENCES op_slot_structures(structure_id) ON DELETE CASCADE,
        token INTEGER NOT NULL, slot_time TEXT NOT NULL, status TEXT NOT NULL,
        patient TEXT NOT NULL, session TEXT NOT NULL, PRIMARY KEY (structure_id, token)
    )""",
    """CREATE TABLE op_slot_sessions (
        structure_id TEXT NOT NULL REFERENCES op_slot_structures(structure_id) ON DELETE CASCADE,
        session INTEGER NOT NULL, from_token INTEGER NOT NULL, to_token INTEGER NOT NULL,
        PRIMARY KEY (structure_id, session)
    )""",
    """CREATE TABLE op_slot_operations (
        id INTEGER PRIMARY KEY CHECK (id = 1), reported_duration TEXT, patient_app_enabled INTEGER
    )""",
    """CREATE TABLE op_slot_reminders (
        reminder INTEGER PRIMARY KEY CHECK (reminder BETWEEN 1 AND 5), reminder_time TEXT, message TEXT
    )""",
)
_DEFAULTS_ID = "new_structure_defaults"


def _table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone()


def read_settings(db):
    if not _table_exists(db, "op_slot_structures"):
        if not _table_exists(db, "op_slot_settings"):
            return {"structures": [], "deletedIds": [], "operations": {}}
        rows = db.execute("SELECT key, payload, kind FROM op_slot_settings ORDER BY rowid DESC").fetchall()
        return {
            "structures": [json.loads(payload) for _, payload, kind in (row.values() for row in rows) if kind == "structure" and payload is not None],
            "deletedIds": [key for key, payload, kind in (row.values() for row in rows) if kind == "structure" and payload is None],
            "operations": {key: json.loads(payload) for key, payload, kind in (row.values() for row in rows) if kind == "operation"},
        }

    report = {"structures": [], "deletedIds": [], "operations": {}}
    days = {}
    slots = {}
    sessions = {}
    for row in db.execute("SELECT structure_id, weekday FROM op_slot_weekdays ORDER BY position"):
        days.setdefault(row["structure_id"], []).append(row["weekday"])
    for row in db.execute("SELECT * FROM op_slot_details ORDER BY token"):
        slots.setdefault(row["structure_id"], []).append({
            "token": row["token"], "time": row["slot_time"], "status": row["status"],
            "patient": row["patient"], "session": row["session"],
        })
    for row in db.execute("SELECT * FROM op_slot_sessions ORDER BY session"):
        sessions.setdefault(row["structure_id"], []).append({
            "session": row["session"], "from": row["from_token"], "to": row["to_token"],
        })
    for row in db.execute("SELECT * FROM op_slot_structures ORDER BY rowid DESC"):
        key = row["structure_id"]
        if row["deleted"]:
            report["deletedIds"].append(key)
            continue
        detail = {
            "doctor": row["doctor"], "start": row["start_time"], "end": row["end_time"],
            "duration": row["duration_minutes"], "days": days.get(key, []),
        }
        if key == _DEFAULTS_ID:
            report["operations"][key] = detail
        else:
            report["structures"].append({
                "id": key, **detail, "slots": slots.get(key, []), "sessions": sessions.get(key, []),
            })
    operation = db.execute("SELECT reported_duration, patient_app_enabled FROM op_slot_operations WHERE id = 1").fetchone()
    if operation:
        if operation["reported_duration"] is not None:
            report["operations"]["reportedDuration"] = operation["reported_duration"]
        if operation["patient_app_enabled"] is not None:
            report["operations"]["patientAppEnabled"] = bool(operation["patient_app_enabled"])
    reminders = db.execute("SELECT reminder_time, message FROM op_slot_reminders ORDER BY reminder").fetchall()
    for field, column in (("reminders", "reminder_time"), ("messages", "message")):
        if reminders and all(row[column] is not None for row in reminders):
            report["operations"][field] = [row[column] for row in reminders]
    return report


def write_structure(db, key, structure, *, create=False):
    values = (
        key, structure and structure["doctor"], structure and structure["start"],
        structure and structure["end"], structure and structure["duration"], structure is None,
    )
    sql = "INSERT INTO op_slot_structures VALUES (?, ?, ?, ?, ?, ?)"
    if not create:
        sql += """ ON CONFLICT(structure_id) DO UPDATE SET doctor=excluded.doctor,
            start_time=excluded.start_time, end_time=excluded.end_time,
            duration_minutes=excluded.duration_minutes, deleted=excluded.deleted"""
    db.execute(sql, values)
    for table in ("op_slot_weekdays", "op_slot_details", "op_slot_sessions"):
        db.execute(f"DELETE FROM {table} WHERE structure_id = ?", (key,))
    if structure is None:
        return
    db.executemany("INSERT INTO op_slot_weekdays VALUES (?, ?, ?)",
                   [(key, index, day) for index, day in enumerate(structure["days"])])
    db.executemany("INSERT INTO op_slot_details VALUES (?, ?, ?, ?, ?, ?)", [
        (key, slot["token"], slot["time"], slot["status"], slot.get("patient") or "", slot.get("session") or "")
        for slot in structure.get("slots", [])
    ])
    db.executemany("INSERT INTO op_slot_sessions VALUES (?, ?, ?, ?)", [
        (key, session["session"], session["from"], session["to"]) for session in structure.get("sessions", [])
    ])


def write_operations(db, values):
    if _DEFAULTS_ID in values:
        write_structure(db, _DEFAULTS_ID, values[_DEFAULTS_ID])
    db.execute("INSERT OR IGNORE INTO op_slot_operations (id) VALUES (1)")
    for key, column in (("reportedDuration", "reported_duration"), ("patientAppEnabled", "patient_app_enabled")):
        if key in values:
            db.execute(f"UPDATE op_slot_operations SET {column} = ? WHERE id = 1", (values[key],))
    for key, column in (("reminders", "reminder_time"), ("messages", "message")):
        if key in values:
            db.executemany(
                f"INSERT INTO op_slot_reminders (reminder, {column}) VALUES (?, ?) "
                f"ON CONFLICT(reminder) DO UPDATE SET {column} = excluded.{column}",
                list(enumerate(values[key], 1)),
            )


@contextmanager
def settings_transaction(db):
    db.execute("PRAGMA foreign_keys = ON")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not _table_exists(db, "op_slot_structures"):
            previous = read_settings(db)
            for sql in _SCHEMA:
                db.execute(sql)
            for structure in reversed(previous["structures"]):
                write_structure(db, structure["id"], structure)
            for key in previous["deletedIds"]:
                write_structure(db, key, None)
            write_operations(db, previous["operations"])
        yield db
