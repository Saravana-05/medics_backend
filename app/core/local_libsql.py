from pathlib import Path
from importlib import import_module
import sqlite3

from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite


def _database_call(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except Exception as error:
        if not isinstance(error, ValueError):
            try:
                libsql_error = import_module("libsql").Error
            except ImportError:
                raise
            if not isinstance(error, libsql_error):
                raise
        message = str(error)
        lower = message.lower()
        if "constraint failed" in lower:
            raise sqlite3.IntegrityError(message) from error
        if "not a database" in lower or "disk image is malformed" in lower:
            failure = sqlite3.DatabaseError(message)
            failure.sqlite_errorcode = (
                sqlite3.SQLITE_NOTADB if "not a database" in lower else sqlite3.SQLITE_CORRUPT
            )
            raise failure from error
        raise sqlite3.OperationalError(message) from error


DatabaseError = sqlite3.DatabaseError
IntegrityError = sqlite3.IntegrityError


class LocalLibSQLDialect(SQLiteDialect_pysqlite):
    driver = "local_libsql"
    supports_statement_cache = True

    def on_connect(self):
        # libSQL does not expose Python UDF registration. E-medix does not use
        # the REGEXP and FLOOR Python functions installed by pysqlite.
        return None

    def do_execute(self, cursor, statement, parameters, context=None):
        _database_call(super().do_execute, cursor, statement, parameters, context)

    def do_executemany(self, cursor, statement, parameters, context=None):
        _database_call(super().do_executemany, cursor, statement, parameters, context)

    def do_execute_no_params(self, cursor, statement, context=None):
        _database_call(super().do_execute_no_params, cursor, statement, context)


class NamedRow(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return tuple(self.values())[key]
        return super().__getitem__(key)


class NamedCursor:
    def __init__(self, cursor):
        self.cursor = cursor

    def __getattr__(self, name):
        return getattr(self.cursor, name)

    def _row(self, values):
        if values is None:
            return None
        return NamedRow(zip((column[0] for column in self.description), values))

    def fetchone(self):
        return self._row(self.cursor.fetchone())

    def fetchall(self):
        return [self._row(values) for values in self.cursor.fetchall()]

    def __iter__(self):
        while (row := self.fetchone()) is not None:
            yield row


class LocalConnection:
    def __init__(self, raw):
        self.raw = raw

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def execute(self, *args):
        return NamedCursor(_database_call(self.raw.execute, *args))

    def __enter__(self):
        self.raw.__enter__()
        return self

    def __exit__(self, *args):
        return self.raw.__exit__(*args)


def connect(path, mode, *, check_same_thread):
    path = Path(path).resolve(strict=True)
    raw = _database_call(
        import_module("libsql").connect,
        str(path),
        _check_same_thread=check_same_thread,
    )
    try:
        _database_call(raw.execute, "PRAGMA foreign_keys = ON")
        if mode == "ro":
            _database_call(raw.execute, "PRAGMA query_only = ON")
        return LocalConnection(raw)
    except BaseException:
        raw.close()
        raise
