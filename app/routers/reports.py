import sqlite3
from secrets import compare_digest

from fastapi import APIRouter, Header, HTTPException, Response

from app.config import settings
from app.schemas.reports import ReportMetadata, ReportRequest, SaveTemplateRequest
from app.services import report_service


router = APIRouter(prefix='/api/reports', tags=['Reports'])


def report_response(action, *args):
    try:
        return action(*args)
    except (LookupError, FileNotFoundError) as error:
        raise HTTPException(404, str(error) if isinstance(error, LookupError) else 'Report resource was not found') from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(503, 'Report storage or database is unavailable') from error


@router.get('/list', response_model=list[ReportMetadata])
def list_reports():
    return [report.metadata for report in report_service.REPORTS.values()]


@router.get('/template/{template_name}')
def template(template_name: str, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    return report_response(report_service.load_template, template_name)


@router.post('/template/{template_name}', status_code=204, response_class=Response)
def update_template(template_name: str, payload: SaveTemplateRequest, x_report_admin_key: str = Header(default='')):
    configured = settings.emedix_report_admin_key
    if not configured:
        raise HTTPException(403, 'Template saving is disabled on this server')
    if not compare_digest(x_report_admin_key.encode(), configured.encode()):
        raise HTTPException(403, 'A valid report administrator key is required')
    if template_name != payload.template_name:
        raise HTTPException(422, 'The template filename must match the URL')
    report_response(report_service.save_template, template_name, payload.mrt_json)
    return Response(status_code=204)


@router.post('/data/{report_id}')
def report_data(report_id: str, request: ReportRequest, x_book_code: str | None = Header(default=None)):
    return report_response(report_service.run_report, report_id, request, x_book_code or None)


@router.get('/schema/{report_id}')
def report_schema(report_id: str):
    return report_response(report_service.get_report_schema, report_id)
