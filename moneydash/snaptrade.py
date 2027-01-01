"""Reads accounts from SnapTrade with a personal key.

The client below can only send GET requests, so nothing here can trade, move money or change a connection.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from . import market
from .categories import sort_all
from .store import MoneyError, Store, cents

log = logging.getLogger(__name__)
BASE = "https://api.snaptrade.com"
KIND = {"investment": "investment", "annuity": "investment", "stock_plan": "investment", "deposit": "bank",
        "line_of_credit": "credit", "mortgage": "loan"}
DEBIT = re.compile(r"cash management|\bCMA\b", re.I)  # Fidelity's account with a debit card, which SnapTrade lists as an investment
HOURS = 6  # SnapTrade itself refreshes accounts once a day
OVERLAP = timedelta(days=30)


def configured() -> bool:
    return bool(os.environ.get("SNAPTRADE_CLIENT_ID") and os.environ.get("SNAPTRADE_CONSUMER_KEY"))


def sign(consumer_key: str, path: str, query: str) -> str:
    text = json.dumps({"content": None, "path": path, "query": query}, separators=(",", ":"), sort_keys=True)
    return base64.b64encode(hmac.new(consumer_key.encode(), text.encode(), hashlib.sha256).digest()).decode()


class SnapTrade:
    def __init__(self, client_id: str, consumer_key: str, opener=urllib.request.urlopen, sleep=time.sleep):
        self.client_id, self.consumer_key, self.opener, self.sleep = client_id, consumer_key, opener, sleep

    def get(self, path: str, **params):
        for attempt in range(4):
            query = urlencode({**params, "clientId": self.client_id, "timestamp": int(time.time())})
            request = urllib.request.Request(f"{BASE}{path}?{query}", method="GET", headers={
                "Signature": sign(self.consumer_key, path, query), "Accept": "application/json", "User-Agent": "money-dashboard"})
            try:
                with self.opener(request, timeout=60) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code in (429, 503) and attempt < 3:
                    wait = e.headers.get("Retry-After") if e.headers else None
                    self.sleep(min(int(wait), 90) if wait and wait.isdigit() else 8 * 2 ** attempt)
                    continue
                raise MoneyError(self._explain(e)) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt < 1:
                    self.sleep(5)
                    continue
                raise MoneyError("Couldn't reach SnapTrade. The app will try again later.") from None
            except ValueError:
                raise MoneyError("SnapTrade sent an answer the app couldn't read.") from None

    @staticmethod
    def _explain(e: urllib.error.HTTPError) -> str:
        if e.code == 401:
            return ("SnapTrade refused the key. Check SNAPTRADE_CLIENT_ID and SNAPTRADE_CONSUMER_KEY, "
                    "and that this machine's clock is right.")
        try:
            detail = str(json.loads(e.read()).get("detail", ""))[:200]
        except (ValueError, AttributeError, OSError):
            detail = ""
        return f"SnapTrade answered with error {e.code}." + (f" It said: {detail}" if detail else "")

    def transactions(self, account: str, start: str | None) -> tuple[list[dict], bool]:
        """Everything since `start`, and whether the whole list arrived."""
        rows: list[dict] = []
        params = {"startDate": start} if start else {}
        while True:
            page = self.get(f"/accounts/{account}/transactions", offset=len(rows), limit=1000, **params)
            data = page.get("data") or []
            rows += data
            total = (page.get("pagination") or {}).get("total")
            if not data or total is None or len(rows) >= total:
                return rows, total is not None and len(rows) >= total


def _decimal(x) -> Decimal | None:
    try:
        d = Decimal(str(x))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def holding(p: dict) -> dict:
    i = p.get("instrument") or {}
    kind = i.get("kind") or "other"
    units, price, cost = (_decimal(p.get(k)) for k in ("units", "price", "cost_basis"))
    times = (_decimal(i.get("multiplier")) if kind == "option" else Decimal(1))
    # Bond prices can be quoted per $100 of face value and the spec doesn't say which, so no value is worked out for them.
    ok = units is not None and times is not None and kind not in ("bond", "future", "future_option", "cfd")
    return {"symbol": i.get("raw_symbol") or i.get("symbol") or i.get("code") or "", "kind": kind,
            "name": i.get("description") or i.get("symbol") or "Unnamed holding",
            "units": None if units is None else str(units), "price": None if price is None else str(price),
            "value": cents(units * price * times) if ok and price is not None else None,
            "cost": cents(units * cost * times) if ok and cost is not None else None,
            "currency": p.get("currency") or i.get("currency") or "USD",
            "is_cash": int(bool(p.get("cash_equivalent")) or kind == "cash")}


def _keys(rows: list[dict]) -> list[str]:
    seen: Counter = Counter()
    out = []
    for r in rows:
        if r.get("transaction_id"):
            out.append("id:" + str(r["transaction_id"]))
            continue
        i = r.get("instrument") or {}
        body = json.dumps([str(r.get("date"))[:10], r.get("type"), r.get("amount"), r.get("units"), i.get("symbol"), r.get("description")])
        seen[body] += 1
        out.append("made:" + hashlib.sha256(f"{body}{seen[body]}".encode()).hexdigest()[:32])
    return out


def sync(store: Store, api: SnapTrade, today: date | None = None) -> dict:
    today = today or date.today()
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    connections = {c["id"]: c for c in api.get("/authorizations")}
    problems = []
    for c in connections.values():
        if c.get("disabled"):
            problems.append(f"{_bank(c)} needs to be reconnected in your SnapTrade dashboard. Its figures here are the last ones received.")
    accounts = [a for a in api.get("/accounts/all").get("results", []) if not a.get("is_paper")]
    for a in accounts:
        try:
            _account(store, api, a, connections.get(a.get("connection_id")) or {}, today, now, problems)
        except MoneyError as e:
            problems.append(f"{a.get('display_name') or 'An account'}: {e}")
    known = {a["id"] for a in accounts}
    for row in store.all("SELECT name, external_id FROM accounts WHERE source='snaptrade' AND hidden=0"):
        if row["external_id"] not in known:
            problems.append(f"SnapTrade no longer lists {row['name']}, so it has stopped updating. Hide it on the Manage accounts page if it's closed.")
    sort_all(store)
    result = {"at": now, "ok": not problems, "accounts": len(accounts), "problems": problems}
    store.put("sync", result)
    return result


def _bank(connection: dict) -> str:
    b = connection.get("brokerage") or {}
    return b.get("display_name") or b.get("name") or connection.get("name") or "A connection"


def _account(store: Store, api: SnapTrade, a: dict, connection: dict, today: date, now: str, problems: list[str]) -> None:
    ext, api_kind = a["id"], a.get("kind") or "investment"
    kind, bank = KIND.get(api_kind, "investment"), _bank(connection)
    name, mask = a.get("display_name") or a.get("raw_type") or bank, str(a.get("masked_account_number") or "")[-4:]
    net = a.get("net_value") or {}
    amount, currency = cents(net.get("amount")), net.get("currency") or "USD"

    # Fetch everything first, so a failure halfway leaves the previous figures alone.
    positions = cash = None
    if kind == "investment":
        if DEBIT.search(f"{a.get('display_name') or ''} {a.get('raw_type') or ''}"):
            kind = "bank"  # day-to-day money; it can still hold investments, so those are read too
        balances = api.get(f"/accounts/{ext}/balances/v2")
        if (balances.get("net_value") or {}).get("amount") is not None:
            amount, currency = cents(balances["net_value"]["amount"]), balances["net_value"].get("currency") or currency
        same = [cents(c.get("amount")) for c in balances.get("cash") or [] if c.get("currency") == currency]
        cash = None if not same or None in same else sum(same)
        positions = [holding(p) for p in api.get(f"/accounts/{ext}/positions/all").get("results") or []]
    row = store.one("SELECT id FROM accounts WHERE source='snaptrade' AND external_id=?", ext)
    last = store.one("SELECT MAX(day) d FROM transactions WHERE account_id=?", row["id"])["d"] if row else None
    start = (date.fromisoformat(last) - OVERLAP).isoformat() if last else None
    rows, complete = api.transactions(ext, start)

    with store.db as db:
        db.execute("INSERT INTO accounts(source, external_id, institution, name, kind, mask, currency) VALUES('snaptrade',?,?,?,?,?,?) "
                   "ON CONFLICT(source, external_id) DO UPDATE SET institution=excluded.institution, mask=excluded.mask, "
                   "currency=excluded.currency, name=CASE WHEN name_by_you THEN name ELSE excluded.name END, "
                   "kind=CASE WHEN kind_by_you THEN kind ELSE excluded.kind END", (ext, bank, name, kind, mask, currency))
        aid = store.one("SELECT id FROM accounts WHERE source='snaptrade' AND external_id=?", ext)["id"]
        db.execute("UPDATE accounts SET cash=?, updated=? WHERE id=?", (cash, now, aid))
        if amount is None:
            problems.append(f"SnapTrade gave no balance for {name}.")
        else:
            store.set_balance(aid, today.isoformat(), amount)
        if positions is not None:
            db.execute("DELETE FROM holdings WHERE account_id=?", (aid,))
            db.executemany("INSERT INTO holdings VALUES(:account_id,:symbol,:name,:kind,:units,:price,:cost,:value,:currency,:is_cash)",
                           [{**p, "account_id": aid} for p in positions])
        kept, skipped = [], 0
        for key, r in zip(_keys(rows), rows):
            cent = cents(r.get("amount"))
            if cent is None or not r.get("date"):
                skipped += 1
                continue
            i = r.get("instrument") or {}
            kept.append(key)
            db.execute("INSERT INTO transactions(account_id, key, bank_id, day, description, amount, type, symbol) VALUES(?,?,?,?,?,?,?,?) "
                       "ON CONFLICT(account_id, key) DO UPDATE SET day=excluded.day, description=excluded.description, "
                       "amount=excluded.amount, type=excluded.type, symbol=excluded.symbol",
                       (aid, key, int(key.startswith("id:")), str(r["date"])[:10], r.get("description") or r.get("type") or "No description",
                        cent, r.get("type") or "", i.get("raw_symbol") or i.get("symbol") or ""))
        if skipped:
            problems.append(f"{skipped} transactions in {name} arrived without an amount or date and were left out.")
        if complete and kept:  # a pending transaction can come back later under a new id
            old = store.all("SELECT id, key FROM transactions WHERE account_id=? AND day>=?", aid, start or "")
            gone = set(kept)
            db.executemany("DELETE FROM transactions WHERE id=?", [(o["id"],) for o in old if o["key"] not in gone])


class Syncer(threading.Thread):
    """Updates in the background every few hours, or when asked."""

    def __init__(self, open_store, make_api=None):
        super().__init__(daemon=True, name="sync")
        self.open_store, self.wake, self.busy = open_store, threading.Event(), False
        self.make_api = make_api or (lambda: SnapTrade(os.environ["SNAPTRADE_CLIENT_ID"], os.environ["SNAPTRADE_CONSUMER_KEY"]))

    def once(self) -> None:
        self.busy = True
        store = self.open_store()
        try:
            sync(store, self.make_api())
        except MoneyError as e:
            store.put("sync", {**(store.get("sync") or {}), "ok": False, "problems": [str(e)]})
        except Exception as e:  # keep the thread alive; the log has the type but never the account data
            log.error("Update failed: %s at line %s", type(e).__name__, e.__traceback__ and e.__traceback__.tb_lineno)
            store.put("sync", {**(store.get("sync") or {}), "ok": False, "problems": ["The update failed unexpectedly. Earlier figures were kept."]})
        finally:
            self.busy = False
        try:
            market.update(store)
        except Exception as e:  # the comparison can wait; your accounts can't
            log.error("S&P 500 update failed: %s", type(e).__name__)
        finally:
            store.close()

    def run(self) -> None:
        while True:
            if configured():
                self.once()
            self.wake.wait(HOURS * 3600)
            self.wake.clear()
