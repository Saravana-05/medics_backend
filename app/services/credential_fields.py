"""Only expose fields declared by the current credentials schema."""
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import sqlite3

SCHEMA = Path(__file__).with_name("credentials_schema.sql")


@lru_cache(maxsize=1)
def schema_fields():
    with closing(sqlite3.connect(":memory:")) as schema:
        schema.executescript(SCHEMA.read_text(encoding="utf-8"))
        return {
            name: tuple(row[1] for row in schema.execute(f'PRAGMA table_info("{name}")'))
            for name, in schema.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }


def projection(table):
    return ", ".join(f'"{field}"' for field in schema_fields()[table])


def add_username_columns(db):
    for table, fields in schema_fields().items():
        required = {field for field in fields if field.endswith("_Username")}
        if required:
            present = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
            for field in required - present:
                db.execute(f'ALTER TABLE "{table}" ADD COLUMN "{field}" TEXT')
