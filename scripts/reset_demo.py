"""Reset the demo data: full stock, no quotes, no conversation, no prescription sent. Safe to run while the service runs."""

import sqlite3
import sys

CATALOGUE_STOCK = {"STD": 40, "HYD": 12, "MINI": 20}  # same as the brief

path = sys.argv[1] if len(sys.argv) > 1 else "data/app.db"
with sqlite3.connect(path) as db:
    for ref, stock in CATALOGUE_STOCK.items():
        db.execute("UPDATE products SET stock = ? WHERE ref = ?", (stock, ref))
    for table in ("quotes", "conversation", "prescription_sends"):
        db.execute(f"DELETE FROM {table}")
print("demo reset:", CATALOGUE_STOCK)
