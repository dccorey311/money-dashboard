"""Safe-to-spend, savings goals, the monthly summary and the S&P 500 comparison. Plain arithmetic on stored records."""
from __future__ import annotations

import re
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta

from .categories import BROKER, NONE, TRADES, payee
from .reports import _counted, _rows, histories, is_income, month_start, recurring
from .store import Store


# ---- goals and safe-to-spend

def _cash(store: Store, a: dict, balance: int | None) -> int | None:
    """What an account holds besides investments. None when that can't be told."""
    if balance is None:
        return None
    held = store.all("SELECT value, currency FROM holdings WHERE account_id=? AND is_cash=0", a["id"])
    if any(h["value"] is None or h["currency"] != "USD" for h in held):
        return a["cash"]
    return balance - sum(h["value"] for h in held)


def goals(store: Store, today: date) -> list[dict]:
    now = {a["id"]: (a, h.on(today.isoformat())) for a, h in histories(store)}
    out = []
    for g in store.all("SELECT * FROM goals ORDER BY id"):
        a, balance = now.get(g["account_id"], (None, None))
        saved = g["saved"] if g["saved"] is not None else balance
        left = None if saved is None else max(0, g["target"] - saved)
        row = {**g, "whole": g["saved"] is None, "saved": saved, "left": left, "account": a and a["name"], "reach": None, "needed": None, "late": False}
        if left and g["monthly"]:
            months = -(-left // g["monthly"])
            row["reach"] = month_start(today, -months).isoformat()[:7] if months <= 1200 else None
        if left and g["by"]:
            by = date.fromisoformat(g["by"])
            row["late"] = by < today
            if not row["late"]:
                row["needed"] = -(-left // max(1, (by.year - today.year) * 12 + by.month - today.month))
        out.append(row)
    return out


def safe_to_spend(store: Store, today: date) -> dict | None:
    """Cash in bank and debit accounts, less what's owed on cards, set aside for goals, or due before the next paycheck."""
    cash, unknown, days = {}, [], []
    owed = 0
    for a, h in _counted(store):
        balance = h.on(today.isoformat())
        if a["kind"] == "bank":
            c = _cash(store, a, balance)
            if c is None:
                unknown.append(a["name"])
            else:
                cash[a["id"]] = c
                days.append(h.days[-1])
        elif a["kind"] == "credit":
            if balance is None:
                unknown.append(a["name"])
            owed -= min(0, balance or 0)
    if not cash:
        return None
    aside: dict[int, int] = defaultdict(int)
    for g in goals(store, today):
        if g["account_id"] in cash:
            aside[g["account_id"]] += max(0, cash[g["account_id"]] if g["whole"] else g["saved"])
    over = [i for i, v in aside.items() if v > max(0, cash[i])]
    kept = sum(min(v, max(0, cash[i])) for i, v in aside.items())
    pay = max(recurring(store, today, income=True), key=lambda r: r["monthly"], default=None)
    payday = next((d for d in pay["ahead"] if d > today.isoformat()), None) if pay else None
    until = payday or (today + timedelta(days=30)).isoformat()
    bills = [{"name": b["name"], "day": d, "amount": b["expected"]} for b in recurring(store, today) for d in b["ahead"] if d <= until]
    due = sum(b["amount"] for b in bills)
    left = sum(cash.values()) - owed - kept - due
    n = max(1, (date.fromisoformat(until) - today).days)
    return {"amount": left, "cash": sum(cash.values()), "owed": owed, "aside": kept, "due": due, "bills": sorted(bills, key=lambda b: b["day"]),
            "payday": payday, "pay": pay and pay["name"], "until": until, "days": n, "daily": left // n if left > 0 else 0, "unknown": unknown,
            "over": [a["name"] for a, _ in _counted(store) if a["id"] in over],
            "as_of": min(days) if min(days) < (today - timedelta(days=3)).isoformat() else None}


# ---- the month in short

def summary(store: Store, month: str, today: date) -> dict:
    start = date.fromisoformat(month + "-01")
    end = month_start(start, -1) - timedelta(days=1)
    running = start <= today <= end
    before = month_start(start, 1)
    # A month still running is compared with the same days of the month before, not all of it.
    cut = min(start - timedelta(days=1), before + timedelta(days=today.day - 1)) if running else start - timedelta(days=1)

    def add_up(a: date, b: date):
        came, went, by, rows = 0, 0, defaultdict(int), _rows(store, a.isoformat(), b.isoformat())
        for r in rows:
            if is_income(r["category"], r["amount"]):
                came += r["amount"]
            else:
                went -= r["amount"]
                by[r["category"]] -= r["amount"]
        return came, went, by, rows

    came, went, by, rows = add_up(start, min(end, today))
    regular = recurring(store, today)
    steady = {r["payee"] for r in regular}
    big = sorted((r for r in rows if r["amount"] < 0 and not is_income(r["category"], r["amount"]) and payee(r["description"]) not in steady),
                 key=lambda r: r["amount"])[:5]
    out = {"in": came, "out": went, "left": came - went, "rate": (came - went) / came if came > 0 else None, "before": None, "changes": [],
           "big": [{k: r[k] for k in ("day", "description", "amount", "category")} for r in big],
           "raises": [{"name": r["name"], "amount": r["amount"], **r["changed"]} for r in regular if r["changed"] and r["changed"]["day"][:7] == month]}
    first = store.one("SELECT MIN(t.day) d FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE a.hidden=0 "
                      "AND a.currency='USD' AND a.kind IN ('bank','credit')")["d"]
    if first and first <= before.isoformat():
        a, b, old, _ = add_up(before, cut)
        out["before"] = {"month": before.isoformat()[:7], "through": cut.isoformat() if running else None, "in": a, "out": b, "left": a - b}
        moved = [{"category": c, "now": by.get(c, 0), "before": old.get(c, 0)} for c in {*by, *old}]
        moved.sort(key=lambda m: (-abs(m["now"] - m["before"]), m["category"]))
        out["changes"] = [m for m in moved if abs(m["now"] - m["before"]) >= 1000][:5]
    return out


# ---- against the S&P 500

MOVES = {"CONTRIBUTION", "WITHDRAWAL", "TRANSFER", "DEPOSIT"}
SHARES = {"EXTERNAL_ASSET_TRANSFER_IN": 1, "EXTERNAL_ASSET_TRANSFER_OUT": -1}
LEAST = 7


def _moved(t: dict) -> bool:
    """Whether a transaction could have changed a balance by something other than the market."""
    if t["type"] in MOVES or t["type"] in SHARES:
        return True
    return bool(t["type"] not in BROKER and t["type"] not in TRADES and t["amount"] and "core account" not in t["description"].lower())


def changes(store: Store, today: date) -> dict[int, dict]:
    """The latest market move in each investment account. Left out when money moved around then, because it can't be told apart."""
    out = {}
    for a, h in _counted(store):
        if a["kind"] != "investment" or a["source"] != "snaptrade" or not h.days:
            continue
        last, i = h.amounts[-1], len(h.days) - 2
        while i >= 0 and h.amounts[i] == last:  # the app checks more often than SnapTrade refreshes
            i -= 1
        if i < 0 or h.amounts[i] <= 0 or (today - date.fromisoformat(h.days[i])).days > 5:
            continue
        early = (date.fromisoformat(h.days[i]) - timedelta(days=1)).isoformat()  # a balance can show a deposit a day late
        near = store.all("SELECT type, amount, description FROM transactions WHERE account_id=? AND day>=? AND day<=?", a["id"], early, h.days[-1])
        if not any(_moved(t) for t in near):
            out[a["id"]] = {"amount": last - h.amounts[i], "part": (last - h.amounts[i]) / h.amounts[i], "since": h.days[i]}
    return out


# ---- IRA deposits

IRA, NOT_IRA = re.compile(r"\bira\b", re.I), re.compile(r"\b(sep|simple|inherited|beneficiary)\b", re.I)
IRA_LIMITS = {2026: 750000, 2027: 750000}  # for people under 50; add each year's when the IRS announces it


def ira(store: Store, today: date) -> list[dict]:
    """Deposits into IRAs by calendar year. Nothing in the data says which tax year a deposit was meant for."""
    ids = [a["id"] for a, _ in _counted(store) if a["source"] == "snaptrade" and IRA.search(a["name"]) and not NOT_IRA.search(a["name"])]
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return [{"year": y, "limit": IRA_LIMITS.get(y), "amount": store.one(
        "SELECT COALESCE(SUM(amount),0) n FROM transactions WHERE amount>0 AND symbol='' AND type IN ('CONTRIBUTION','DEPOSIT','TRANSFER') "
        f"AND substr(day,1,4)=? AND account_id IN ({marks})", str(y), *ids)["n"]} for y in (today.year, today.year - 1)]


def performance(store: Store, today: date, days: int | None) -> dict | None:
    """Time-weighted return: the gain between each pair of balances, with money added or taken out removed, multiplied together.

    Money counts as moved at the start of the stretch. If a balance shows it a day late, the two errors cancel out."""
    everyone = [(a, h) for a, h in _counted(store) if a["kind"] == "investment" and h.days]
    mine = [(a, h) for a, h in everyone if a["source"] == "snaptrade"]  # hand-entered balances don't say what was a deposit
    if not mine:
        return None
    out = {"ready": False, "left_out": [a["name"] for a, _ in everyone if a["source"] != "snaptrade"], "points": [], "skipped": 0, "unsure": 0}
    first = min(h.days[0] for _, h in mine)
    out["ready_on"] = (date.fromisoformat(first) + timedelta(days=LEAST)).isoformat()
    closes = store.all("SELECT day, close FROM closes ORDER BY day")
    at, price = [c["day"] for c in closes], [c["close"] for c in closes]
    out["priced"] = at[-1] if at else None
    if not at:
        return out
    start = max(first, at[0], (today - timedelta(days=days)).isoformat() if days else first)
    end = min(today.isoformat(), at[-1])
    dates = sorted({d for _, h in mine for d in h.days if start <= d <= end})
    if len(dates) < 2 or (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days < LEAST:
        return out
    flows, blind = defaultdict(int), set()
    marks = ",".join("?" * len(mine))
    for t in store.all(f"SELECT account_id, day, amount, type, symbol, description FROM transactions WHERE day>? AND day<=? AND account_id IN ({marks})",
                       dates[0], dates[-1], *(a["id"] for a, _ in mine)):
        key = (t["account_id"], dates[bisect_right(dates, t["day"]) - (t["day"] in dates)])
        if t["type"] in SHARES or (t["type"] == "TRANSFER" and t["symbol"] and not t["amount"]):
            if t["amount"]:
                flows[key] += SHARES[t["type"]] * abs(t["amount"])
            else:
                blind.add(key[1])  # shares moved, but nothing says what they were worth
        elif t["type"] in MOVES:
            flows[key] += t["amount"]
        elif t["type"] not in BROKER and t["type"] not in TRADES and t["amount"] and "core account" not in t["description"].lower():
            out["unsure"] += 1
    close = lambda d: price[bisect_right(at, d) - 1]
    you = index = 1.0
    points, wait = [{"day": dates[0], "you": 0, "index": 0}], False
    for a, b in zip(dates, dates[1:]):
        held = [(acc["id"], h.on(a), h.on(b)) for acc, h in mine if h.on(a) is not None]
        base = sum(v for _, v, _ in held) + sum(flows[(i, b)] for i, _, _ in held)
        if b in blind or wait or base <= 0:
            out["skipped"] += 1  # left out of both lines, so they still cover the same days
        else:
            you *= sum(v for _, _, v in held) / base
            index *= close(b) / close(a)
        wait = b in blind  # the balance can catch up a day later
        points.append({"day": b, "you": round((you - 1) * 1e4), "index": round((index - 1) * 1e4)})
    step = max(1, len(points) // 180)
    out.update(ready=True, since=dates[0], through=dates[-1], you=you - 1, index=index - 1,
               points=[p for i, p in enumerate(points) if (len(points) - 1 - i) % step == 0 or i == 0])
    return out
