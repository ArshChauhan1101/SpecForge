import hashlib
import sqlite3

DB_PATH = "app.db"


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS users ("
        "id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()


def find_user(email, password):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT id, email FROM users WHERE email = ? AND password_hash = ?",
        (email, hashlib.sha256(password.encode()).hexdigest()),
    ).fetchone()
    conn.close()
    return dict(row) if row else None
