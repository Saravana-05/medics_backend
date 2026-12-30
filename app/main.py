from contextlib import asynccontextmanager
from app.core.local_libsql import DatabaseError, IntegrityError
from datetime import date
from typing import Literal
from zipfile import BadZipFile

from fastapi import FastAPI, Header, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from app.services import file_management

from app.routers import op_appointments, personnel_router
from app.routers.clinical_workspace import router as clinical_workspace_router
from app.routers.restore import authorized, router as restore_router
from app.routers.day_closure import router as day_closure_router
from app.core.config import BUNDLE_DIR, FRONTEND_ORIGIN
from app.services.book_archive import (
    OverwriteRequired, clear_inspected_archives, inspect_uploaded_backup, list_backups,
    source_drive,
)
from app.services.book_service import (
    close_book, create_book, delete_book, ensure_profile_schema, get_active_book, list_books, open_book, resolve_active_code,
    book_edit_details, modify_book,
    # START: MODIFY_BOOK_SETTINGS_REMOVABLE
    set_modify_book_transaction,
    # END: MODIFY_BOOK_SETTINGS_REMOVABLE
)


@asynccontextmanager
async def lifespan(app):
    ensure_profile_schema()
    file_management.initialize()
    try:
        yield
    finally:
        close_book()
        clear_inspected_archives()


app = FastAPI(title="E-Medix Backend", lifespan=lifespan)
app.include_router(personnel_router)
app.include_router(clinical_workspace_router)
app.include_router(op_appointments.router)
app.include_router(restore_router)
app.include_router(day_closure_router)
frontend_origins = ["http://localhost:5173", "http://127.0.0.1:5173", "https://medix.skiode.com", "https://www.medix.skiode.com"]
if FRONTEND_ORIGIN:
    frontend_origins.append(FRONTEND_ORIGIN)

app.add_middleware(
    CORSMiddleware,
    allow_origins=frontend_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


class CreateBookRequest(BaseModel):
    financial_year: str | None = None
    company_name: str = Field(max_length=50)
    short_code: str | None = None
    start_date: str | None = None
    from_date: str | None = None
    to_date: str | None = None
    document_no_mode: Literal["Continuous", "Reset Everyday"] = "Continuous"
    number_of_shifts: int = Field(default=1, ge=1, le=5)
    auto_backup_day_closure: Literal["Yes", "No"] = "Yes"
    users: list[str] = Field(default_factory=list)
    password: str = ""


class SuperPasswordRequest(BaseModel):
    password: str


@app.post("/api/v1/books/validate-super-password")
def validate_super_password(request: SuperPasswordRequest):
    return {"valid": file_management.password_valid(request.password)}


@app.get("/api/v1/books/last-opened")
def last_opened_book():
    return {"book_code": file_management.metadata("last_opened")}


class OpenBookRequest(BaseModel):
    book_code: str


UI_DIR = (BUNDLE_DIR / "ui").resolve()
UI_INDEX = UI_DIR / "index.html"


@app.get("/health", include_in_schema=False)
def health():
    return {"status": "ok"}


@app.get("/")
def home():
    if UI_INDEX.is_file():
        return FileResponse(UI_INDEX)
    return {"message": "E-Medix Backend is running successfully"}


@app.post("/api/v1/books/create")
def create_new_book(request: CreateBookRequest):
    try:
        if not file_management.password_valid(request.password):
            raise HTTPException(403, "Invalid Password")
        year, first, last, start = file_management.book_settings(
            request.financial_year, request.from_date, request.to_date, request.start_date
        )
        settings = request.model_dump(include={"document_no_mode", "number_of_shifts", "auto_backup_day_closure"})
        settings.update(from_date=first, to_date=last, start_date=start,
                        users=list(dict.fromkeys(["Admin", *(user.strip() for user in request.users if user.strip())])))
        return create_book(year, request.company_name, request.short_code, start, settings=settings)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except FileExistsError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except IntegrityError as error:
        raise HTTPException(status_code=409, detail="Book already exists or conflicts with existing data") from error
    except (OSError, DatabaseError) as error:
        raise HTTPException(status_code=500, detail="Book could not be created") from error


@app.get("/api/v1/books")
def available_books():
    return list_books()


@app.get("/api/v1/books/active")
def active_book(x_book_code: str | None = Header(default=None)):
    return get_active_book(x_book_code)


@app.post("/api/v1/books/close", status_code=204, response_class=Response)
def close_company_book(x_book_code: str | None = Header(default=None)):
    active = get_active_book(x_book_code)
    if active:
        file_management.remember("last_closed", active["book_code"])
    close_book(x_book_code)
    return Response(status_code=204)


@app.post("/api/v1/books/open")
def open_selected_book(request: OpenBookRequest, x_book_code: str | None = Header(default=None)):
    return open_company_book(request.book_code, x_book_code)


@app.post("/api/v1/books/{book_code}/open")
def open_company_book(book_code: str, x_book_code: str | None = Header(default=None)):
    try:
        book = open_book(book_code, remember=x_book_code is None)
        file_management.remember("last_opened", book_code)
        return book
    except (LookupError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, DatabaseError) as error:
        raise HTTPException(status_code=409, detail="Company database could not be opened") from error


@app.delete("/api/v1/books/{book_code}", status_code=204, response_class=Response)
def delete_company_book(book_code: str, x_book_code: str | None = Header(default=None), x_restore_token: str = Header(default="")):
    authorized(x_restore_token)
    archive_response(require_active_book, book_code, x_book_code)
    try:
        delete_book(book_code, hard_delete=True)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (OSError, ValueError, DatabaseError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return Response(status_code=204)

class BookModifyRequest(BaseModel):
    company_name: str = Field(max_length=50)
    start_date: date


@app.get("/api/v1/books/{book_code}/edit")
def edit_book_details(book_code: str, x_book_code: str = Header(default="")):
    archive_response(require_active_book, book_code, x_book_code)
    return archive_response(book_edit_details, book_code)


@app.put("/api/v1/books/{book_code}/edit")
def save_book_details(book_code: str, request: BookModifyRequest, x_book_code: str = Header(default=""),
                      x_restore_token: str = Header(default="")):
    authorized(x_restore_token)
    archive_response(require_active_book, book_code, x_book_code)
    return archive_response(modify_book, book_code, request.company_name, request.start_date.isoformat())


# START: MODIFY_BOOK_SETTINGS_REMOVABLE
class ModifyBookSettingsRequest(BaseModel):
    transacted: bool


@app.put("/api/v1/books/{book_code}/edit/settings")
def modify_book_settings(book_code: str, request: ModifyBookSettingsRequest, x_book_code: str = Header(default=""),
                         x_restore_token: str = Header(default="")):
    authorized(x_restore_token)
    archive_response(require_active_book, book_code, x_book_code)
    return archive_response(set_modify_book_transaction, book_code, request.transacted)
# END: MODIFY_BOOK_SETTINGS_REMOVABLE


class BackupDrive(BaseModel):
    target_drive: str | None = None


class BackupAllRequest(BackupDrive):
    backup_user: str = Field(default="Admin", max_length=100)


class BookArchiveRequest(BackupDrive, OpenBookRequest):
    backup_user: str = Field(default="Admin", max_length=100)


class BackupFolderRequest(BaseModel):
    path: str
    scope: Literal["current_book", "all_data"] | None = None
    book_code: str | None = None


class BackupCopyRequest(BaseModel):
    path: str
    scope: Literal["current_book", "all_data"] | None = None
    book_code: str | None = None


class BackupHistoryRefreshRequest(BaseModel):
    scope: Literal["current_book", "all_data"] = "current_book"
    book_code: str | None = None


def require_active_book(book_code, header):
    if resolve_active_code(header) != book_code:
        raise ValueError("Select the book before running this action")


def archive_response(action, *args):
    try:
        return action(*args)
    except OverwriteRequired as error:
        raise HTTPException(status_code=409, detail=error.detail) from error
    except (LookupError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, BadZipFile, KeyError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except (OSError, DatabaseError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/v1/books/backup-settings")
def backup_settings():
    return {"source_drive": archive_response(source_drive)}


@app.get("/api/v1/books/backup/drives")
def backup_drives():
    return archive_response(file_management.list_mounted_drives)


@app.post("/api/v1/books/backup")
def backup_current_book(request: BookArchiveRequest, x_book_code: str | None = Header(default=None)):
    archive_response(require_active_book, request.book_code, x_book_code)
    return archive_response(file_management.backup, request.book_code, request.target_drive, request.backup_user)


@app.get("/api/v1/books/backup/status")
def current_backup_status(
    scope: Literal["current_book", "all_data"] = "current_book",
    book_code: str | None = None,
    x_book_code: str | None = Header(default=None),
):
    if scope == "all_data":
        return archive_response(file_management.backup_status, "all_data", None)
    code = archive_response(resolve_active_code, x_book_code)
    if book_code is not None:
        archive_response(require_active_book, book_code, x_book_code)
    return archive_response(file_management.backup_status, "current_book", code)


@app.get("/api/v1/books/backup/history")
def current_backup_history(
    scope: Literal["current_book", "all_data"] = "current_book",
    book_code: str | None = None,
    x_book_code: str | None = Header(default=None),
):
    if scope == "all_data":
        return archive_response(file_management.history, "all_data", None)
    code = archive_response(resolve_active_code, x_book_code)
    if book_code is not None:
        archive_response(require_active_book, book_code, x_book_code)
    return archive_response(file_management.history, "current_book", code)


@app.post("/api/v1/books/backup/history/refresh")
def refresh_backup_history(
    request: BackupHistoryRefreshRequest | None = None,
    x_book_code: str | None = Header(default=None),
):
    payload = request or BackupHistoryRefreshRequest()
    if payload.scope == "all_data":
        return archive_response(file_management.refresh_history, "all_data", None)
    code = archive_response(resolve_active_code, x_book_code)
    if payload.book_code is not None:
        archive_response(require_active_book, payload.book_code, x_book_code)
    return archive_response(file_management.refresh_history, "current_book", code)


@app.post("/api/v1/books/backup/open-folder")
def open_backup_folder(request: BackupFolderRequest, x_book_code: str | None = Header(default=None)):
    if request.scope == "all_data":
        return archive_response(file_management.open_folder, request.path, "all_data", None)
    if request.scope == "current_book":
        code = archive_response(resolve_active_code, x_book_code)
        if request.book_code is not None:
            archive_response(require_active_book, request.book_code, x_book_code)
        return archive_response(file_management.open_folder, request.path, "current_book", code)
    try:
        code = resolve_active_code(x_book_code)
    except LookupError:
        code = request.book_code
    return archive_response(file_management.open_folder, request.path, None, code)


@app.post("/api/v1/books/backup/copy-file")
def copy_backup_file(request: BackupCopyRequest, x_book_code: str | None = Header(default=None)):
    if request.scope == "all_data":
        return archive_response(file_management.copy_file, request.path, "all_data", None)
    if request.scope == "current_book":
        code = archive_response(resolve_active_code, x_book_code)
        if request.book_code is not None:
            archive_response(require_active_book, request.book_code, x_book_code)
        return archive_response(file_management.copy_file, request.path, "current_book", code)
    try:
        code = resolve_active_code(x_book_code)
    except LookupError:
        code = request.book_code
    return archive_response(file_management.copy_file, request.path, None, code)


@app.get("/api/v1/books/backup/download")
def download_backup(
    scope: Literal["current_book", "all_data"] = "current_book",
    book_code: str | None = None,
    target_drive: str = "SERVER",
    check_only: bool = False,
    x_book_code: str | None = Header(default=None),
):
    if scope == "current_book":
        if not book_code or not x_book_code:
            raise HTTPException(400, "Select the book before downloading")
        archive_response(require_active_book, book_code, x_book_code)
    if check_only:
        return {"available": archive_response(file_management.backup_download_available, scope, book_code, target_drive)}
    path = archive_response(file_management.backup_download_path, scope, book_code, target_drive)
    if not file_management.backup_zip_accessible(path):
        raise HTTPException(404, "Backup ZIP file was not found. Create a backup first.")
    return FileResponse(path, filename=path.name, media_type="application/zip")


@app.post("/api/v1/books/backup-all")
def backup_all(request: BackupAllRequest):
    return archive_response(file_management.backup_all, request.target_drive, request.backup_user)


@app.get("/api/v1/books/backups")
def available_backups(target_drive: str | None = None, mode: Literal["all", "local"] = "local"):
    return archive_response(list_backups, target_drive, mode)


@app.post("/api/v1/books/backups/inspect")
def inspect_backup(file: UploadFile):
    try:
        return archive_response(inspect_uploaded_backup, file.file, file.filename)
    except RuntimeError as error:
        raise HTTPException(status_code=400, detail="ZIP cannot be read") from error
    finally:
        file.file.close()


if UI_INDEX.is_file():
    if (UI_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=UI_DIR / "assets"), name="ui-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_ui(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        candidate = (UI_DIR / full_path).resolve()
        if not candidate.is_relative_to(UI_DIR):
            raise HTTPException(status_code=404, detail="Not Found")
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(UI_INDEX)
