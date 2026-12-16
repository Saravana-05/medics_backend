import json
import re
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from app.config import settings
from app.core.config import DATA_DIR, PROFILE_DB, TEMPLATE_DB, load_setting
from app.schemas.reports import ReportFilter, ReportMetadata, ReportRequest
from app.services.book_service import connect_existing, get_book


BUNDLED_TEMPLATES = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[2])) / 'app' / 'report_templates'
TEMPLATE_LIMIT = 5 * 1024 * 1024
TEMPLATE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,95}\.mrt')
COMMON_FILTERS = {'date_from', 'date_to', 'doctor_id', 'department', 'status'}


def template_directory():
    if getattr(sys, 'frozen', False):
        root = Path(load_setting('EMEDIX_PROJECT_ROOT', str(Path(sys.executable).parent)))
        return root / 'Data' / 'report_templates'
    return DATA_DIR / 'report_templates'


def company_info(book_code):
    if not book_code:
        return [{'CompanyName': 'E-Medix'}]
    with closing(connect_existing(PROFILE_DB, 'ro')) as db:
        book = get_book(db, book_code)
    return [{'CompanyName': book['company_name']}]


def outpatient_appointments(request):
    with closing(connect_existing(settings.op_appointments_db or TEMPLATE_DB, 'ro')) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            ('op_appointment_bookings',),
        ).fetchone():
            return []
        return db.execute(
            """
            SELECT appointment_date AS AppointmentDate, doctor AS Doctor,
                   CASE WHEN cancelled_at IS NULL THEN 'Booked' ELSE 'Cancelled' END AS Status,
                   COUNT(*) AS Appointments
            FROM op_appointment_bookings
            WHERE (? IS NULL OR appointment_date >= ?)
              AND (? IS NULL OR appointment_date <= ?)
              AND (? IS NULL OR doctor = ? COLLATE NOCASE)
              AND (? IS NULL OR (cancelled_at IS NULL AND ? = 'Booked')
                             OR (cancelled_at IS NOT NULL AND ? = 'Cancelled'))
            GROUP BY AppointmentDate, Doctor, Status
            ORDER BY AppointmentDate, Doctor, Status
            """,
            (request.date_from.isoformat() if request.date_from else None,) * 2
            + (request.date_to.isoformat() if request.date_to else None,) * 2
            + (request.doctor_id,) * 2 + (request.status,) * 3,
        ).fetchall()


@dataclass(frozen=True)
class ReportDefinition:
    metadata: ReportMetadata
    query: Callable[[ReportRequest], list[dict]]
    sample: dict


OUTPATIENT = ReportDefinition(
    metadata=ReportMetadata(
        report_id='outpatient_appointments',
        name='Outpatient appointments',
        description='Booking totals by appointment date, doctor, and status across the outpatient register.',
        template_filename='outpatient_appointments_report.mrt',
        available_filters=[
            ReportFilter(name='date_from', label='From date', type='date'),
            ReportFilter(name='date_to', label='To date', type='date'),
            ReportFilter(name='doctor_id', label='Doctor name', type='text'),
            ReportFilter(name='status', label='Status', type='select', options=['Booked', 'Cancelled']),
        ],
    ),
    query=outpatient_appointments,
    sample={'AppointmentDate': '2026-01-15', 'Doctor': 'Example Doctor', 'Status': 'Booked', 'Appointments': 3},
)
REPORTS = {OUTPATIENT.metadata.report_id: OUTPATIENT}


def get_report(report_id):
    if report_id not in REPORTS:
        raise LookupError('Unknown report')
    return REPORTS[report_id]


def filter_row(request):
    return {
        'DateFrom': str(request.date_from or ''), 'DateTo': str(request.date_to or ''),
        'Doctor': request.doctor_id or '', 'Department': request.department or '',
        'Status': request.status or '',
    }


def get_report_schema(report_id):
    definition = get_report(report_id)
    return {
        'CompanyInfo': [{'CompanyName': 'Example Clinic'}],
        'Filters': [filter_row(ReportRequest())],
        'Records': [definition.sample],
    }


def run_report(report_id, request, book_code):
    definition = get_report(report_id)
    if request.report_id is not None and request.report_id != report_id:
        raise ValueError('The request report ID must match the URL')
    available = {item.name: item for item in definition.metadata.available_filters}
    supplied = request.model_dump(exclude_none=True, exclude={'report_id', 'filters'})
    unexpected = (supplied.keys() | request.filters.keys()) - available.keys()
    if unexpected:
        raise ValueError('Unsupported filters: ' + ', '.join(sorted(unexpected)))
    if supplied.keys() & request.filters.keys():
        raise ValueError('Each filter may be supplied only once')
    values = supplied | request.filters
    validated = ReportRequest.model_validate({
        **{name: value for name, value in values.items() if name in COMMON_FILTERS},
        'filters': {name: value for name, value in values.items() if name not in COMMON_FILTERS},
    })
    for name, item in available.items():
        value = getattr(validated, name) if name in COMMON_FILTERS else validated.filters.get(name)
        if item.options and value is not None and value not in item.options:
            raise ValueError(f'{item.label} must be one of: {", ".join(item.options)}')
    return {'CompanyInfo': company_info(book_code), 'Filters': [filter_row(validated)], 'Records': definition.query(validated)}


def validated_template_path(directory, name):
    if not TEMPLATE_NAME.fullmatch(name):
        raise ValueError('Invalid MRT template filename')
    path = directory / name
    if path.resolve().parent != directory.resolve():
        raise ValueError('Invalid MRT template path')
    return path


def load_template(name):
    override = validated_template_path(template_directory(), name)
    source = override if override.is_file() else validated_template_path(BUNDLED_TEMPLATES, name)
    with source.open('rb') as stream:
        content = stream.read(TEMPLATE_LIMIT + 1)
    if len(content) > TEMPLATE_LIMIT:
        raise ValueError('MRT template is too large')
    return json.loads(content)


def save_template(name, payload):
    directory = template_directory()
    target = validated_template_path(directory, name)
    if not isinstance(payload.get('Pages'), dict) or not payload['Pages']:
        raise ValueError('The MRT must contain at least one report page')
    content = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(content) > TEMPLATE_LIMIT:
        raise ValueError('MRT template is too large')
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as staging:
        path = Path(staging) / target.name
        path.write_bytes(content)
        path.replace(target)
