import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app.services.book_service import generate_book_code
from app.services.file_management import book_settings
from app.services.financial_period import normalize_period
from migrate_periods import migrate


class PeriodTests(unittest.TestCase):
    def test_formats_and_codes(self):
        for value in ("2026-2027", "2026 -27", "2026-27.26-27-002",
                      "2026-2027 · 26-27-002", "2026-2027-26-27-002"):
            self.assertEqual(normalize_period(value), "2026 -27")
            self.assertEqual(generate_book_code(value, "002"), "26-27-002")
        self.assertEqual(normalize_period("2099-2100"), "2099 -00")
        with self.assertRaises(ValueError):
            normalize_period("2026-2028")
        self.assertEqual(book_settings("2025 -26", None, None, None)[0], "2025 -26")

    def test_migration(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            backup = Path(tmp) / "backup"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE books(company_name TEXT, financial_year TEXT, book_code TEXT PRIMARY KEY);
                INSERT INTO books VALUES ('Clinic','2026-2027 · 26-27-002','26-27-002'),(' CLINIC ','2026 -27','other');
                CREATE TABLE vouchers(book TEXT REFERENCES books(book_code));
                INSERT INTO vouchers VALUES ('26-27-002');
                CREATE TABLE backup_history(financial_period TEXT);
                INSERT INTO backup_history VALUES ('2025-2026'), ('2 Periods');
            """)
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                migrate([path], backup)
            db.execute("DELETE FROM books WHERE book_code='other'")
            db.commit()
            migrate([path], backup)
            migrate([path], backup)
            self.assertEqual(db.execute("SELECT financial_year FROM books JOIN vouchers ON book=book_code").fetchall(), [("2026 -27",)])
            self.assertEqual(db.execute("SELECT * FROM backup_history").fetchall(), [("2025 -26",), ("2 Periods",)])
            db.close()
