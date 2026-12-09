from app.services.book_service import generate_book_code

financial_year = "2025-2026"

book_code = generate_book_code(financial_year, "002")
assert book_code == "25-26-002"
assert generate_book_code("2026-2027", "002") == "26-27-002"

print("Generated Book Code:", book_code)