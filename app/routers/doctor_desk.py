import json
import sqlite3
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.services.book_service import company_connection, resolve_active_code


def require_local_workstation(request: Request):
    # The local backend does not verify the role of the remote login service.
    if request.client is None or request.client.host not in {'127.0.0.1', '::1'}:
        raise HTTPException(403, 'Doctor’s Desk records are available on the local workstation only')


router = APIRouter(prefix='/api/v1', tags=['Doctor’s Desk'], dependencies=[Depends(require_local_workstation)])
TABLE_SQL = '''
CREATE TABLE IF NOT EXISTS doctor_desk_patients (
    id TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    consultation TEXT NOT NULL DEFAULT '{}',
    prescription_date TEXT,
    prescriber TEXT NOT NULL DEFAULT ''
)
'''


class DeskPatientPayload(BaseModel):
    profile: dict[str, Any]
    consultation: dict[str, Any] | None = None
    prescriber: str | None = Field(default=None, max_length=250)


def book_action(code, action, *, write=False):
    if not code:
        raise HTTPException(400, 'Open a company book first')
    try:
        with company_connection(resolve_active_code(code), write=write) as (book, db):
            if write:
                db.execute('BEGIN IMMEDIATE')
                db.execute(TABLE_SQL)
            return action(book, db)
    except (FileNotFoundError, LookupError) as error:
        raise HTTPException(404, 'Company book was not found') from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, 'This patient already exists in the selected book') from error
    except (sqlite3.Error, OSError) as error:
        raise HTTPException(503, 'The company database is unavailable') from error


def table_exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", ('doctor_desk_patients',)).fetchone()


def patient_row(db, patient_id):
    row = db.execute('SELECT * FROM doctor_desk_patients WHERE id = ?', (patient_id,)).fetchone() if table_exists(db) else None
    if row is None:
        raise HTTPException(404, 'Patient was not found in the selected book')
    return row


def desk_record(row):
    return {**json.loads(row['profile']), 'consultation': json.loads(row['consultation'])}


@router.get('/doctor-desk/patients')
def list_patients(response: Response, x_book_code: str | None = Header(default=None)):
    response.headers['Cache-Control'] = 'no-store'
    return book_action(x_book_code, lambda _, db: [
        desk_record(row) for row in db.execute('SELECT * FROM doctor_desk_patients ORDER BY rowid')
    ] if table_exists(db) else [])


def save_patient(db, patient_id, payload, *, create):
    profile = dict(payload.profile)
    if not patient_id or len(patient_id) > 250 or str(profile.get('id') or '') != patient_id:
        raise ValueError('A valid patient ID matching the request is required')
    profile.pop('consultation', None)
    profile['id'] = patient_id
    previous = None if create else patient_row(db, patient_id)
    consultation = json.loads(previous['consultation']) if previous else {}
    changes = payload.consultation or {}
    prescription_date = previous['prescription_date'] if previous else None
    prescriber = previous['prescriber'] if previous else ''
    if 'drugs' in changes and changes['drugs'] != consultation.get('drugs', []):
        if not isinstance(changes['drugs'], list) or any(not isinstance(item, dict) for item in changes['drugs']):
            raise ValueError('Prescription medicines must be a list of objects')
        prescription_date = date.today().isoformat()
        prescriber = payload.prescriber or ''
    consultation.update(changes)
    serialized = (json.dumps(profile, allow_nan=False), json.dumps(consultation, allow_nan=False), prescription_date, prescriber)
    if create:
        db.execute('INSERT INTO doctor_desk_patients (profile, consultation, prescription_date, prescriber, id) VALUES (?, ?, ?, ?, ?)', (*serialized, patient_id))
    else:
        db.execute('UPDATE doctor_desk_patients SET profile=?, consultation=?, prescription_date=?, prescriber=? WHERE id=?', (*serialized, patient_id))
    return {**profile, 'consultation': consultation}


@router.post('/doctor-desk/patients', status_code=201)
def create_patient(payload: DeskPatientPayload, x_book_code: str | None = Header(default=None)):
    return book_action(x_book_code, lambda _, db: save_patient(db, str(payload.profile.get('id') or ''), payload, create=True), write=True)


@router.put('/doctor-desk/patients/{patient_id}')
def update_patient(patient_id: str, payload: DeskPatientPayload, x_book_code: str | None = Header(default=None)):
    return book_action(x_book_code, lambda _, db: save_patient(db, patient_id, payload, create=False), write=True)


@router.delete('/doctor-desk/patients/{patient_id}', status_code=204, response_class=Response)
def delete_patient(patient_id: str, x_book_code: str | None = Header(default=None)):
    def remove(_, db):
        patient_row(db, patient_id)
        db.execute('DELETE FROM doctor_desk_patients WHERE id = ?', (patient_id,))
        return Response(status_code=204)

    return book_action(x_book_code, remove, write=True)


@router.get('/doctor-desk/patients/{patient_id}/prescription')
def saved_prescription(patient_id: str, response: Response, x_book_code: str | None = Header(default=None)):
    response.headers['Cache-Control'] = 'no-store'
    def load(book, db):
        row = patient_row(db, patient_id)
        profile = json.loads(row['profile'])
        medicines = json.loads(row['consultation']).get('drugs', [])
        if not medicines:
            raise HTTPException(404, 'Save a prescription before opening the report')
        pairs = {'Name': 'name', 'Dose': 'intake', 'Frequency': 'period', 'Days': 'days', 'Timing': 'when', 'Instructions': 'detail'}
        return {
            'Prescription': [{
                'Clinic': book['company_name'], 'Patient': profile.get('name', ''),
                'PatientId': str(profile.get('patientId') or patient_id), 'Doctor': row['prescriber'],
                'Date': row['prescription_date'] or '',
            }],
            'Medicines': [
                {'Number': str(index), **{
                    label: str(drug.get(key) or '') if drug.get(key) != '—' else '' for label, key in pairs.items()
                }} for index, drug in enumerate(medicines, 1)
            ],
        }

    return book_action(x_book_code, load)
