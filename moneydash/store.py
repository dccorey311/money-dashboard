"""SQLite storage. Money is kept as whole cents, so sums are exact."""
from __future__ import annotations

import json
import sqlite3
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, external_id TEXT, institution TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL, kind TEXT NOT NULL, kind_by_you INTEGER NOT NULL DEFAULT 0, name_by_you INTEGER NOT NULL DEFAULT 0,
  mask TEXT NOT NULL DEFAULT '', currency TEXT NOT NULL DEFAULT 'USD', hidden INTEGER NOT NULL DEFAULT 0,
  cash INTEGER, note TEXT NOT NULL DEFAULT '', updated TEXT, UNIQUE(source, external_id));
CREATE TABLE IF NOT EXISTS balances(
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, day TEXT NOT NULL, amount INTEGER NOT NULL,
  PRIMARY KEY(account_id, day));
CREATE TABLE IF NOT EXISTS transactions(
  id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  key TEXT NOT NULL, bank_id INTEGER NOT NULL DEFAULT 0, day TEXT NOT NULL, description TEXT NOT NULL,
  amount INTEGER NOT NULL, type TEXT NOT NULL DEFAULT '', symbol TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT 'Uncategorized', by_you INTEGER NOT NULL DEFAULT 0, UNIQUE(account_id, key));
CREATE INDEX IF NOT EXISTS by_day ON transactions(day);
CREATE TABLE IF NOT EXISTS holdings(
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE, symbol TEXT NOT NULL, name TEXT NOT NULL,
  kind TEXT NOT NULL, units TEXT, price TEXT, cost INTEGER, value INTEGER, currency TEXT NOT NULL,
  is_cash INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS rules(payee TEXT PRIMARY KEY, category TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS budgets(category TEXT PRIMARY KEY, amount INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS goals(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, target INTEGER NOT NULL, saved INTEGER, monthly INTEGER NOT NULL DEFAULT 0, by TEXT,
  account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL);
CREATE TABLE IF NOT EXISTS ignored(payee TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS closes(day TEXT PRIMARY KEY, close REAL NOT NULL);
CREATE TABLE IF NOT EXISTS journal(
  id INTEGER PRIMARY KEY, ticker TEXT NOT NULL, day TEXT NOT NULL, call TEXT NOT NULL, why TEXT NOT NULL,
  change_mind TEXT NOT NULL, price REAL);
CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

SPENDING_KINDS = ("bank", "credit")  # accounts whose transactions are day-to-day money
KINDS = {"bank": "Bank or debit card", "credit": "Credit card", "investment": "Investments", "property": "Property", "loan": "Loan"}


class MoneyError(ValueError):
    """A problem worth explaining to the person using the app."""


def cents(value) -> int | None:
    """Turns '1,234.50', '(12.00)', '-$3' or a number into cents. None when it is not an amount."""
    if value is None or isinstance(value, bool):
        return None
    s = str(value).strip().replace("$", "").replace(",", "").replace("\u2212", "-").replace(" ", "")
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    if s.endswith("-"):
        s = "-" + s[:-1]
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if not d.is_finite() or abs(d) > Decimal(10) ** 13:
        return None
    return int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


class Store:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(path, timeout=20)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def all(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def get(self, key: str, default=None):
        row = self.one("SELECT value FROM state WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def put(self, key: str, value) -> None:
        with self.db:
            self.db.execute("REPLACE INTO state VALUES(?,?)", (key, json.dumps(value)))

    def account(self, account_id: int) -> dict:
        row = self.one("SELECT * FROM accounts WHERE id=?", account_id)
        if not row:
            raise MoneyError("That account no longer exists.")
        return row

    def set_balance(self, account_id: int, day: str, amount: int) -> None:
        self.db.execute("REPLACE INTO balances VALUES(?,?,?)", (account_id, day, amount))
