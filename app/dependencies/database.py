from fastapi import Header, HTTPException

from app.services.book_service import company_connection, resolve_active_code


def active_db(x_book_code: str | None = Header(default=None)):
    try:
        code = resolve_active_code(x_book_code)
        with company_connection(code, write=True, check_same_thread=False) as (_, connection):
            yield connection
    except (LookupError, FileNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
