from fastapi import Header, HTTPException
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.core.config import TEMPLATE_DB
from app.services.book_service import company_connection, connect_existing, resolve_active_code


template_engine = create_engine("sqlite://", creator=lambda: connect_existing(TEMPLATE_DB), poolclass=NullPool)


def active_db(x_book_code: str | None = Header(default=None)):
    try:
        code = resolve_active_code(x_book_code)
        with company_connection(code, write=True, check_same_thread=False) as (_, connection):
            yield connection
    except (LookupError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
