"""Tables and small helpers. SQLite for the demo and tests, Postgres in production (DATABASE_URL)."""

import os
from functools import lru_cache

from sqlalchemy import (
    Column,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    func,
    insert,
)
from sqlalchemy.exc import IntegrityError

metadata = MetaData()

products = Table(
    "products", metadata,
    Column("ref", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("surface_m2", Numeric(6, 2), nullable=False),
    Column("unit_price", Numeric(10, 2), nullable=False),
    Column("stock", Integer, nullable=False),
)

# One row per inbound WhatsApp message ID (wamid): a replayed webhook is ignored.
processed_messages = Table(
    "processed_messages", metadata,
    Column("sid", String, primary_key=True),
    Column("created_at", DateTime, server_default=func.now()),
)

# A confirmed quote is the order: its stock is reserved.
quotes = Table(
    "quotes", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("phone", String, nullable=False),
    Column("number", Integer, nullable=False),
    Column("status", String, nullable=False),  # active | superseded | cancelled | confirmed
    Column("items_json", Text, nullable=False),
    Column("total", Numeric(10, 2), nullable=False),
    Column("created_at", DateTime, server_default=func.now()),
    UniqueConstraint("phone", "number"),
)

conversation = Table(
    "conversation", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("phone", String, nullable=False, index=True),
    Column("role", String, nullable=False),  # client | assistant
    Column("text", Text, nullable=False),
    Column("created_at", DateTime, server_default=func.now()),
)

# One send per patient and per prescription content: stops a second send of the same file.
prescription_sends = Table(
    "prescription_sends", metadata,
    Column("patient_id", String, nullable=False),
    Column("file_sha256", String, nullable=False),
    Column("message_sid", String, nullable=False),
    Column("sent_at", DateTime, server_default=func.now()),
    UniqueConstraint("patient_id", "file_sha256"),
)


@lru_cache(maxsize=1)
def engine():
    url = os.environ.get("DATABASE_URL", "sqlite:///data/app.db")
    eng = create_engine(url)
    metadata.create_all(eng)
    return eng


def claim(table, **values) -> bool:
    """Insert a row that a unique key protects. False means it already exists."""
    try:
        with engine().begin() as conn:
            conn.execute(insert(table).values(**values))
        return True
    except IntegrityError:
        return False


def claim_message(sid: str) -> bool:
    return claim(processed_messages, sid=sid)
