"""Offline SQLite backfill. Dry run by default. Stop the application before --apply."""
import argparse
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path

from app.core.config import DATA_DIR, PROFILE_DB, PROFILE_MIRROR_DB, TEMPLATE_DB
from app.services.book_service import company_path
from app.services.financial_period import history_label, normalize_period

FIELDS = {"books": "financial_year", "company_info": "financial_year",
          "backup_history": "financial_period"}


def plan(db):
    changes = []
    seen = {}
    for table, field in FIELDS.items():
        columns = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
        if field not in columns:
            continue
        for row in db.execute(f"SELECT rowid AS rid, * FROM {table}"):
            old = row[field]
            if table == "backup_history" and not old:
                continue
            new = history_label(old) if table == "backup_history" else normalize_period(old)
            if table != "backup_history":
                key = (table, " ".join(row["company_name"].split()).casefold(), new)
                if key in seen:
                    raise ValueError(f"Duplicate {new}: {seen[key]} and {row['book_code']}. Review both books.")
                seen[key] = row["book_code"]
            if new != old:
                changes.append((table, field, new, row["rid"], old))
    return changes


def migrate(paths, backup=None):
    with ExitStack() as stack:
        pending = []
        for path in sorted(set(paths)):
            mode = "rw" if backup else "ro"
            db = stack.enter_context(closing(sqlite3.connect(path.resolve().as_uri()+"?mode="+mode, uri=True)))
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if backup else "BEGIN")
            changes = plan(db)
            print(path, len(changes), "changes")
            if changes:
                pending.append((path, db, changes))
        if not backup or not pending:
            return
        backup.mkdir(parents=True, exist_ok=False)
        for i, (path, db, changes) in enumerate(pending):
            dest = backup / f"{i}-{path.name}"
            with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as src, closing(sqlite3.connect(dest)) as out:
                src.backup(out)
            for table, field, new, rid, old in changes:
                cursor = db.execute(f"UPDATE {table} SET {field}=? WHERE rowid=? AND {field}=?", (new, rid, old))
                if cursor.rowcount != 1:
                    raise RuntimeError(f"Unexpected row count in {path}")
            if plan(db) or db.execute("PRAGMA foreign_key_check").fetchone() or db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError(f"Integrity check failed for {path}")
        # No file commits until every update and constraint check has succeeded.
        for _, db, _ in pending:
            db.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", type=Path, metavar="NEW_BACKUP_DIRECTORY")
    parser.add_argument("--include-external", action="store_true")
    args = parser.parse_args()
    paths = {PROFILE_DB, *(p for p in (PROFILE_MIRROR_DB, TEMPLATE_DB) if p.is_file())}
    paths.update(p for p in DATA_DIR.glob("*/*.db") if p.stem == p.parent.name)
    with closing(sqlite3.connect(PROFILE_DB.resolve().as_uri()+"?mode=ro", uri=True)) as registry:
        registry.row_factory = sqlite3.Row
        for row in registry.execute("SELECT * FROM books"):
            try:
                path = company_path(row).resolve()
            except FileNotFoundError:
                print("Missing book:", row["book_code"])
                continue
            if path.is_relative_to(DATA_DIR.resolve()) or args.include_external:
                paths.add(path)
            else:
                print("External book skipped:", path)
    migrate(paths, args.apply)
