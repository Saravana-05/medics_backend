
import sqlite3
import shutil
from contextlib import closing

from app.core.config import TEMPLATE_DB, PROFILE_DB, DATA_DIR


def generate_book_code(financial_year):
    parts = financial_year.strip().split("-")

    if len(parts) != 2 or not all(
        part.isdigit() and len(part) == 4 for part in parts
    ):
        raise ValueError("Financial year must be in YYYY-YYYY format")

    start_year, end_year = parts
    year_code = f"{start_year[-2:]}-{end_year[-2:]}"

    with closing(sqlite3.connect(PROFILE_DB)) as connection, connection:
        cursor = connection.cursor()

        cursor.execute(
            """
            SELECT book_code
            FROM books
            WHERE financial_year = ?
            """,
            (financial_year,)
        )

        existing_codes = cursor.fetchall()

    serial_numbers = []

    for row in existing_codes:
        code = row[0]

        try:
            serial_numbers.append(int(code.rsplit("-", 1)[1]))
        except (ValueError, IndexError):
            continue

    next_number = max(serial_numbers, default=0) + 1

    return f"{year_code}-{next_number:03d}"


def create_book(financial_year, company_name, short_code):

    financial_year = financial_year.strip()
    company_name = company_name.strip()
    short_code = short_code.strip()

    if not company_name or not short_code:
        raise ValueError("Company name and short code are required")

    if not TEMPLATE_DB.exists():
        raise FileNotFoundError("Template database not found")

    if not PROFILE_DB.exists():
        raise FileNotFoundError("Profile database not found")

    book_code = generate_book_code(financial_year)

    book_folder = DATA_DIR / book_code
    database_path = book_folder / f"{book_code}.db"

    if book_folder.exists():
        raise FileExistsError(f"Book folder already exists: {book_code}")

    book_folder.mkdir(parents=True, exist_ok=False)

    try:
        # Copy the template database
        shutil.copy2(TEMPLATE_DB, database_path)

        # Insert hospital details into the new database
        with closing(sqlite3.connect(database_path)) as connection, connection:
            connection.execute(
                """
                INSERT INTO company_info (
                    company_name,
                    financial_year,
                    short_code,
                    book_code
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    company_name,
                    financial_year,
                    short_code,
                    book_code
                )
            )

        # Register the hospital in Profile.db
        with closing(sqlite3.connect(PROFILE_DB)) as connection, connection:
            connection.execute(
                """
                INSERT INTO books (
                    company_name,
                    financial_year,
                    short_code,
                    book_code,
                    database_path
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    company_name,
                    financial_year,
                    short_code,
                    book_code,
                    str(database_path)
                )
            )

        return {
            "message": "Hospital created successfully",
            "company_name": company_name,
            "financial_year": financial_year,
            "short_code": short_code,
            "book_code": book_code,
            "database_path": str(database_path)
        }

    except Exception:
        # Remove the incomplete folder if creation fails
        shutil.rmtree(book_folder, ignore_errors=True)
        raise
