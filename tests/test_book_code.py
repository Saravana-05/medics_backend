from app.services.book_service import generate_book_code

financial_year = "2025-2026"

book_code = generate_book_code(financial_year)

print("Generated Book Code:", book_code)