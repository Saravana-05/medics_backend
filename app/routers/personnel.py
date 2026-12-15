from fastapi import APIRouter, Form, Header, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.schemas.personnel import (
    DesignationHistoryRequest,
    DesignationHistoryResponse,
    DocumentUploadResponse,
    HistoryKind,
    PhotoUploadResponse,
    QualificationHistoryRequest,
    QualificationHistoryResponse,
    StaffDirectoryResponse,
    StaffProfileRequest,
    StaffProfileResponse,
)
from app.services import personnel_service as service


router = APIRouter(prefix="/api/staff", tags=["Personnel Profile"])
HistoryRequest = DesignationHistoryRequest | QualificationHistoryRequest
HistoryResponse = DesignationHistoryResponse | QualificationHistoryResponse


def _call(book_code, action, *args):
    try:
        with service.personnel_book(book_code):
            return action(*args)
    except service.PersonnelError as error:
        raise HTTPException(error.status_code, error.detail) from error
    except (LookupError, FileNotFoundError) as error:
        raise HTTPException(404, 'The selected book is unavailable') from error
    except (SQLAlchemyError, OSError) as error:
        raise HTTPException(500, 'Personnel database operation failed') from error


def _payload(model):
    return model.model_dump(mode="json", exclude_unset=True)


def _history_payload(kind, payload):
    schema = DesignationHistoryRequest if kind == "designations" else QualificationHistoryRequest
    try:
        return _payload(schema.model_validate(_payload(payload)))
    except ValidationError as error:
        raise HTTPException(422, detail=error.errors(include_context=False)) from error


def _file(path, media_type=None):
    return FileResponse(path, media_type=media_type, filename=path.name, content_disposition_type="inline",
                        headers={"X-Content-Type-Options": "nosniff"})


@router.get("/lookups", response_model=dict[str, list[str]])
def staff_lookups(book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return service.staff_lookups(book_code)


@router.get("", response_model=StaffDirectoryResponse, response_model_exclude_unset=True)
def list_staff(discipline: str | None = None, search: str | None = None, include_hidden: bool = False,
               include_history: bool = False, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _call(book_code, service.list_staff, discipline, search, include_hidden, include_history)


@router.get("/{staff_id}", response_model=StaffProfileResponse, response_model_exclude_unset=True)
def get_staff(staff_id: str, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _call(book_code, service.get_staff, staff_id)


@router.post("", status_code=201, response_model=StaffProfileResponse, response_model_exclude_unset=True)
def create_staff(payload: StaffProfileRequest, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _call(book_code, service.create_staff, _payload(payload))


@router.put("/{staff_id}", response_model=StaffProfileResponse, response_model_exclude_unset=True)
def update_staff(staff_id: str, payload: StaffProfileRequest, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _call(book_code, service.update_staff, staff_id, _payload(payload))


@router.delete("/{staff_id}", status_code=204)
def hide_staff(staff_id: str, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    _call(book_code, service.hide_staff, staff_id)
    return Response(status_code=204)


@router.post("/{staff_id}/photo", response_model=PhotoUploadResponse)
def upload_photo(staff_id: str, file: UploadFile, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    try:
        return _call(book_code, service.upload_photo, staff_id, file.file)
    finally:
        file.file.close()


@router.get("/{staff_id}/photo")
def serve_photo(staff_id: str, book: str | None = None, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _file(_call(book_code or book, service.get_photo_path, staff_id))


@router.post("/{staff_id}/documents", status_code=201, response_model=DocumentUploadResponse)
def upload_document(staff_id: str, file: UploadFile, kind: HistoryKind = Form(),
                    history_id: str | None = Form(default=None), book_code: str | None = Header(default=None, alias="X-Book-Code")):
    try:
        return _call(book_code, service.upload_document, staff_id, file.file, kind, history_id)
    finally:
        file.file.close()


@router.get("/{staff_id}/documents/{filename}")
def serve_document(staff_id: str, filename: str, book: str | None = None, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _file(_call(book_code or book, service.get_document_path, staff_id, filename), "application/pdf")


# Keep the fixed photo and document routes ahead of parameterized history routes.
@router.get("/{staff_id}/{kind}", response_model=list[HistoryResponse])
def list_history(staff_id: str, kind: HistoryKind, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _call(book_code, service.list_history, staff_id, kind)


@router.get("/{staff_id}/{kind}/{history_id}", response_model=HistoryResponse)
def get_history(staff_id: str, kind: HistoryKind, history_id: str, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _call(book_code, service.get_history, staff_id, kind, history_id)


@router.post("/{staff_id}/{kind}", status_code=201, response_model=HistoryResponse)
def add_history(staff_id: str, kind: HistoryKind, payload: HistoryRequest, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _call(book_code, service.add_history, staff_id, kind, _history_payload(kind, payload))


@router.put("/{staff_id}/{kind}/{history_id}", response_model=HistoryResponse)
def update_history(staff_id: str, kind: HistoryKind, history_id: str, payload: HistoryRequest, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    return _call(book_code, service.update_history, staff_id, kind, history_id, _history_payload(kind, payload))


@router.delete("/{staff_id}/{kind}/{history_id}", status_code=204)
def delete_history(staff_id: str, kind: HistoryKind, history_id: str, book_code: str | None = Header(default=None, alias="X-Book-Code")):
    _call(book_code, service.delete_history, staff_id, kind, history_id)
    return Response(status_code=204)
