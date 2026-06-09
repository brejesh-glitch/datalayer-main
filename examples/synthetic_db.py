"""Build a small synthetic SQLite database for demos and tests.

All values are fake. The point is realistic *structure* (a FK, an email column, a
status enum, an SSN, timestamps, a currency amount) so the heuristic hypothesizer
has something to reason about — without touching any real client data.
"""

from __future__ import annotations

import sqlite3


def build(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(
        """
        CREATE TABLE customers (
            id          INTEGER PRIMARY KEY,
            email       TEXT,
            phone       TEXT,
            ssn         TEXT,
            signup_date TEXT,
            status      TEXT
        );
        CREATE TABLE orders (
            id          INTEGER PRIMARY KEY,
            cust_ref_id INTEGER,
            amount      REAL,
            created_at  TEXT,
            notes       TEXT
        );
        """
    )
    statuses = ["active", "churned", "trial"]
    customers = [
        (
            i,
            f"user{i}@example.com",
            f"555-010-{1000 + i:04d}",
            f"{100 + i:03d}-{10 + i:02d}-{1000 + i:04d}",
            f"2025-0{1 + (i % 9)}-15",
            statuses[i % len(statuses)],
        )
        for i in range(1, 31)
    ]
    conn.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?)", customers)

    orders = [
        (
            i,
            ((i - 1) % 30) + 1,  # references an existing customer id
            round(10 + i * 1.5, 2),
            f"2025-1{i % 2}-20T10:30:00",
            f"order note {i}",
        )
        for i in range(1, 61)
    ]
    conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", orders)
    conn.commit()
    return conn
