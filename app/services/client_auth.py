"""Organization and login data lives outside every book and its backups."""
from contextlib import closing
import hashlib
import secrets
import sqlite3

from app.core.config import BASE_DIR, load_setting

CLIENT_DB = BASE_DIR / "Data" / "Clients.db"
ROLES = {"doctor": "OP Desk", "office": "Front Desk", "platform": "Platform Desk"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    client_id TEXT PRIMARY KEY COLLATE NOCASE, organization TEXT NOT NULL,
    phone TEXT, address TEXT
);
CREATE TABLE IF NOT EXISTS client_users (
    id INTEGER PRIMARY KEY, client_id TEXT NOT NULL COLLATE NOCASE REFERENCES clients,
    name TEXT NOT NULL, email TEXT NOT NULL, role TEXT NOT NULL,
    salt BLOB NOT NULL, password_hash BLOB NOT NULL, UNIQUE(client_id, id)
);
CREATE TABLE IF NOT EXISTS login_identifiers (
    client_id TEXT NOT NULL COLLATE NOCASE, identifier TEXT NOT NULL COLLATE NOCASE,
    user_id INTEGER NOT NULL, PRIMARY KEY(client_id, identifier),
    FOREIGN KEY(client_id, user_id) REFERENCES client_users(client_id, id)
);
CREATE TABLE IF NOT EXISTS desktop_setup (
    id INTEGER PRIMARY KEY CHECK(id=1), client_id TEXT NOT NULL REFERENCES clients
);
"""


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


def initialize():
    CLIENT_DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(CLIENT_DB)) as db, db:
        db.executescript(SCHEMA)


def assigned_client():
    with closing(sqlite3.connect(CLIENT_DB)) as db:
        row = db.execute("SELECT client_id FROM desktop_setup WHERE id=1").fetchone()
    return load_setting("EMEDIX_CLIENT_ID", row[0] if row else "").strip()


def seed_samples():
    """Explicit local test setup only. Never replace an existing organization."""
    initialize()
    samples = [
        ("TEST001", "Dr. Aravind Kumar", "opdesk@gmail.com", "doctor"),
        ("TEST001", "Priya Subramanian", "frontdesk@gmail.com", "office"),
        ("TEST001", "Platform Admin", "platformdesk@gmail.com", "platform"),
        ("TEST002", "Demo Doctor", "doctor@demo.test", "doctor"),
    ]
    with closing(sqlite3.connect(CLIENT_DB)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        for code, name in [("TEST001", "Demo Hospital"), ("TEST002", "Demo Clinic")]:
            if not db.execute("INSERT OR IGNORE INTO clients(client_id,organization) VALUES (?,?)",
                              (code, name)).rowcount:
                continue
            for client, user, email, role in samples:
                if client != code:
                    continue
                salt = secrets.token_bytes(16)
                uid = db.execute(
                    "INSERT INTO client_users(client_id,name,email,role,salt,password_hash) VALUES (?,?,?,?,?,?)",
                    (code, user, email, role, salt, password_digest("Password@123", salt)),
                ).lastrowid
                db.execute("INSERT INTO login_identifiers VALUES (?,?,?)", (code, email, uid))
            if code == "TEST001" and db.execute("SELECT count(*) FROM clients").fetchone()[0] == 1:
                db.execute("INSERT INTO desktop_setup VALUES (1,?)", (code,))


def authenticate(client_id, username, password):
    with closing(sqlite3.connect(CLIENT_DB)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("""
            SELECT u.*, c.organization FROM login_identifiers i
            JOIN client_users u ON u.client_id=i.client_id AND u.id=i.user_id
            JOIN clients c ON c.client_id=u.client_id
            WHERE i.client_id=? AND i.identifier=?
        """, (client_id.strip(), username.strip())).fetchone()
    digest = password_digest(password, row["salt"] if row else bytes(16))
    if not row or not secrets.compare_digest(digest, row["password_hash"]):
        return None
    if row["role"] not in ROLES:
        return None
    return {**{key: row[key] for key in ("id", "client_id", "name", "email", "role", "organization")},
            "roleName": ROLES[row["role"]]}


if __name__ == "__main__":
    seed_samples()
