"""SQLite customer storage for CRM records extracted by Gemini 3.1 Flash-Lite."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Any

from config import CUSTOMERS_DB_PATH


@dataclass(frozen=True)
class CustomerRecord:
    """Stored CRM customer record extracted from spoken audio."""

    id: int
    customer_name: str | None
    phone: str | None
    address: str | None
    product_note: str | None
    source_branch: str
    transcript: str
    extractor_model: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize record to JSON-ready dict."""
        return asdict(self)


def init_db(db_path: Path = CUSTOMERS_DB_PATH) -> None:
    """Create the customers table if it does not already exist."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS customers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                customer_name TEXT,
                phone TEXT,
                address TEXT,
                product_note TEXT,
                source_branch TEXT NOT NULL,
                transcript TEXT NOT NULL,
                extractor_model TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.commit()


def insert_customer(
    customer_name: str | None,
    phone: str | None,
    address: str | None,
    product_note: str | None,
    source_branch: str,
    transcript: str,
    extractor_model: str,
    db_path: Path = CUSTOMERS_DB_PATH,
) -> CustomerRecord:
    """Insert an extracted customer into SQLite and return the saved record."""
    init_db(db_path)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO customers (
                customer_name, phone, address, product_note,
                source_branch, transcript, extractor_model, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                customer_name,
                phone,
                address,
                product_note,
                source_branch,
                transcript,
                extractor_model,
                now_iso,
            ),
        )
        conn.commit()
        row_id = int(cur.lastrowid)
    return CustomerRecord(
        id=row_id,
        customer_name=customer_name,
        phone=phone,
        address=address,
        product_note=product_note,
        source_branch=source_branch,
        transcript=transcript,
        extractor_model=extractor_model,
        created_at=now_iso,
    )


def list_customers(
    limit: int = 50,
    db_path: Path = CUSTOMERS_DB_PATH,
) -> list[CustomerRecord]:
    """Return the most recent CRM customer records."""
    if not db_path.is_file():
        return []
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, customer_name, phone, address, product_note,
                   source_branch, transcript, extractor_model, created_at
            FROM customers
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [CustomerRecord(*row) for row in rows]


def clear_customers(db_path: Path = CUSTOMERS_DB_PATH) -> int:
    """Delete all stored customer rows (used for demo reset/tests)."""
    if not db_path.is_file():
        return 0
    with sqlite3.connect(db_path) as conn:
        cur = conn.execute("DELETE FROM customers")
        conn.commit()
        return int(cur.rowcount or 0)
