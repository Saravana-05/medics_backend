from contextlib import asynccontextmanager
import sqlite3
from typing import Literal
from zipfile import BadZipFile

from fastapi import FastAPI, Header, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.routers import op_appointments, personnel_router
from app.routers.clinical_workspace import router as clinical_workspace_router
from app.core.config import FRONTEND_ORIGIN
from app.services.book_archive import (
    OverwriteRequired, backup_all_books, backup_book, clear_inspected_archives, inspect_uploaded_backup, list_backups,
    restore_all_books, restore_book, restore_create_book, restore_inspected_backup, source_drive,
)
from app.services.book_service import (
    close_book, create_book, delete_book, ensure_profile_schema, get_active_book, list_books, open_book, resolve_active_code,
)


@asynccontextmanager
async def lifespan(app):
    ensure_profile_schema()
    try:
        yield
    finally:
        close_book()
        clear_inspected_archives()


app = FastAPI(title="E-Medix Backend", lifespan=lifespan)
app.include_router(personnel_router)
app.include_router(clinical_workspace_router)
app.include_router(op_appointments.router)
frontend_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
if FRONTEND_ORIGIN:
    frontend_origins.append(FRONTEND_ORIGIN)

app.add_middleware(
    CORSMiddleware,
    allow_origins=frontend_origins,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


class CreateBookRequest(BaseModel):
    financial_year: str
    company_name: str
    short_code: str | None = None
    start_date: str | None = None


class OpenBookRequest(BaseModel):
    book_code: str


@app.get("/")
def home():
    return {"message": "E-Medix Backend is running successfully"}


@app.post("/api/v1/books/create")
def create_new_book(request: CreateBookRequest):
    try:
        return create_book(request.financial_year, request.company_name, request.short_code, request.start_date)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except FileExistsError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except sqlite3.IntegrityError as error:
        raise HTTPException(status_code=409, detail="Book already exists or conflicts with existing data") from error
    except (OSError, sqlite3.DatabaseError) as error:
        raise HTTPException(status_code=500, detail="Book could not be created") from error


@app.get("/api/v1/books")
def available_books():
    return list_books()


@app.get("/api/v1/books/active")
def active_book(x_book_code: str | None = Header(default=None)):
    return get_active_book(x_book_code)


@app.post("/api/v1/books/close", status_code=204, response_class=Response)
def close_company_book(x_book_code: str | None = Header(default=None)):
    close_book(x_book_code)
    return Response(status_code=204)


@app.post("/api/v1/books/open")
def open_selected_book(request: OpenBookRequest, x_book_code: str | None = Header(default=None)):
    return open_company_book(request.book_code, x_book_code)


@app.post("/api/v1/books/{book_code}/open")
def open_company_book(book_code: str, x_book_code: str | None = Header(default=None)):
    try:
        return open_book(book_code, remember=x_book_code is None)
    except (LookupError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, sqlite3.DatabaseError) as error:
        raise HTTPException(status_code=409, detail="Company database could not be opened") from error


@app.delete("/api/v1/books/{book_code}", status_code=204, response_class=Response)
def delete_company_book(book_code: str, x_book_code: str | None = Header(default=None)):
    archive_response(require_active_book, book_code, x_book_code)
    try:
        delete_book(book_code, hard_delete=True)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (OSError, ValueError, sqlite3.DatabaseError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return Response(status_code=204)

class BackupDrive(BaseModel):
    target_drive: str | None = None


class BookArchiveRequest(BackupDrive, OpenBookRequest):
    pass


class RestoreCreateRequest(OpenBookRequest):
    mode: Literal["all", "local"]
    backup_zip_path: str | None = None
    temp_token: str | None = None
    confirm_overwrite: bool = False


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
    except (OSError, sqlite3.DatabaseError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.get("/api/v1/books/backup-settings")
def backup_settings():
    return {"source_drive": archive_response(source_drive)}


@app.post("/api/v1/books/backup")
def backup_current_book(request: BookArchiveRequest, x_book_code: str | None = Header(default=None)):
    archive_response(require_active_book, request.book_code, x_book_code)
    return archive_response(backup_book, request.book_code, request.target_drive)


@app.post("/api/v1/books/backup-all")
def backup_all(request: BackupDrive):
    return archive_response(backup_all_books, request.target_drive)


@app.post("/api/v1/books/restore")
def restore_current_book(request: BookArchiveRequest, x_book_code: str | None = Header(default=None)):
    archive_response(require_active_book, request.book_code, x_book_code)
    return archive_response(restore_book, request.book_code, request.target_drive)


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


@app.post("/api/v1/books/restore-create")
def restore_new_book(request: RestoreCreateRequest):
    if bool(request.temp_token) == bool(request.backup_zip_path):
        raise HTTPException(status_code=400, detail="Select exactly one backup source")
    if request.temp_token:
        return archive_response(restore_inspected_backup, request.temp_token, request.mode, request.book_code, request.confirm_overwrite)
    return archive_response(restore_create_book, request.backup_zip_path, request.mode, request.book_code, request.confirm_overwrite)


class RestoreAllRequest(BaseModel):
    backup_zip_path: str | None = None
    temp_token: str | None = None


@app.post("/api/v1/books/restore-all")
def restore_all(request: RestoreAllRequest):
    if bool(request.temp_token) == bool(request.backup_zip_path):
        raise HTTPException(status_code=400, detail="Select exactly one backup source")
    return archive_response(restore_all_books, request.backup_zip_path, request.temp_token)
