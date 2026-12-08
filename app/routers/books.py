import sqlite3

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.services.book_service import create_book


router = APIRouter()

class CreateBookRequest(BaseModel):
    financial_year: str
    company_name: str
    short_code: str


@router.get("/")
def home():
    return {
        "message": "E-Medix Backend is running successfully"
    }


@router.post("/api/v1/books/create")
def create_new_book(request: CreateBookRequest):

    try:
        result = create_book(
            financial_year=request.financial_year,
            company_name=request.company_name,
            short_code=request.short_code
        )

        return result

    except ValueError as error:
        raise HTTPException(
            status_code=400,
            detail=str(error)
        )

    except FileExistsError as error:
        raise HTTPException(
            status_code=409,
            detail=str(error)
        )

    except sqlite3.IntegrityError as error:
        raise HTTPException(
            status_code=409,
            detail=f"Database conflict: {error}"
        )

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=str(error)
        )
