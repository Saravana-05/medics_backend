from app.services.book_service import company_connection, delete_book, list_books, open_book

__all__ = ["company_connection", "hide_book", "list_books", "open_book"]


def hide_book(book_code):
    delete_book(book_code)
