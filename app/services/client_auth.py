from contextlib import closing
import hashlib
import secrets
import sqlite3

from app.core.config import DATA_DIR

USER_DB = DATA_DIR / "Users.db"
ROLES = {"doctor": "OP Desk", "office": "Front Desk", "platform": "Platform Desk"}
DESK_ALIASES = {f"{desk}@gmail.com": desk for desk in ("opdesk", "frontdesk", "platformdesk")}


def initialize():
    USER_DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(USER_DB)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                salt BLOB NOT NULL,
                password_hash BLOB NOT NULL
            )
        """)


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def authenticate(username, password):
    username = username.strip()
    with closing(sqlite3.connect(USER_DB)) as db:
        db.row_factory = sqlite3.Row
        query = "SELECT id, username, name, role, salt, password_hash FROM users WHERE username = ?"
        row = db.execute(query, (username,)).fetchone()
        alias = DESK_ALIASES.get(username.lower())
        if row is None and alias:
            row = db.execute(query, (alias,)).fetchone()
    digest = password_digest(password, row["salt"] if row else bytes(16))
    if not row or not secrets.compare_digest(digest, row["password_hash"]) or row["role"] not in ROLES:
        return None
    return {**{key: row[key] for key in ("id", "username", "name", "role")},
            "roleName": ROLES[row["role"]]}


def seed_samples():
    """Explicit local test setup. Never seed a populated directory."""
    initialize()
    with closing(sqlite3.connect(USER_DB)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            return
        for username, name, role in [
            ("opdesk", "Dr. Aravind Kumar", "doctor"),
            ("frontdesk", "Priya Subramanian", "office"),
            ("platformdesk", "Platform Admin", "platform"),
            ("doctor", "Demo Doctor", "doctor"),
        ]:
            salt = secrets.token_bytes(16)
            db.execute(
                "INSERT INTO users(username,name,role,salt,password_hash) VALUES (?,?,?,?,?)",
                (username, name, role, salt, password_digest("Password@123", salt)),
            )


if __name__ == "__main__":
    seed_samples()
