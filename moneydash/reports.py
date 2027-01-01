"""Every figure the pages show. All of it is arithmetic on stored records; unknown values stay unknown (None)."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from itertools import accumulate
from statistics import median

from .categories import INCOME, NONE, TRANSFER, payee
from .store import SPENDING_KINDS, Store

GROUPS = {"bank": "Bank and debit card", "investment": "Investments", "property": "Property", "credit": "Credit cards", "loan": "Loans"}


class History:
    """One account's balance on any day, or None for days nothing is known about."""

    def __init__(self, account: dict, anchors: list[tuple[str, int]], moves: list[tuple[str, int]]):
        self.days, self.amounts = [d for d, _ in anchors], [a for _, a in anchors]
        self.move_days = [d for d, _ in moves]
        self.totals = [0, *accumulate(a for _, a in moves)]
        # Only bank files list every movement of the balance. A broker's list also has sweeps and trades, so it can't be run backwards.
        self.forward = self.back = account["kind"] in SPENDING_KINDS and account["source"] == "file"
        self.first = self.days[0] if self.days else None
        if self.first and self.back and self.move_days and self.move_days[0] <= self.first:
            self.first = (date.fromisoformat(self.move_days[0]) - timedelta(days=1)).isoformat()

    def _moved(self, day: str) -> int:
        return self.totals[bisect_right(self.move_days, day)]

    def on(self, day: str) -> int | None:
        if self.first is None or day < self.first:
            return None
        i = bisect_right(self.days, day) - 1
        if i < 0:
            return self.amounts[0] - self._moved(self.days[0]) + self._moved(day)
        return self.amounts[i] + (self._moved(day) - self._moved(self.days[i]) if self.forward else 0)

    def gap(self) -> tuple[str, str, int] | None:
        """The latest stretch between two statement balances that the transactions don't explain."""
        if self.forward and len(self.days) > 1:
            a, b = self.days[-2], self.days[-1]
            missing = self.amounts[-1] - self.amounts[-2] - (self._moved(b) - self._moved(a))
            if missing:
                return a, b, missing
        return None


def histories(store: Store) -> list[tuple[dict, History]]:
    anchors, moves = defaultdict(list), defaultdict(list)
    for r in store.all("SELECT * FROM balances ORDER BY day"):
        anchors[r["account_id"]].append((r["day"], r["amount"]))
    for r in store.all("SELECT account_id, day, SUM(amount) total FROM transactions GROUP BY account_id, day ORDER BY day"):
        moves[r["account_id"]].append((r["day"], r["total"]))
    return [(a, History(a, anchors[a["id"]], moves[a["id"]])) for a in store.all("SELECT * FROM accounts ORDER BY institution, name, id")]


def accounts(store: Store, today: date) -> list[dict]:
    out = []
    for a, h in histories(store):
        gap = h.gap()
        span = store.one("SELECT MIN(day) first, MAX(day) last, COUNT(*) n FROM transactions WHERE account_id=?", a["id"])
        out.append({**{k: a[k] for k in ("id", "source", "institution", "name", "kind", "mask", "currency", "updated")},
                    "hidden": bool(a["hidden"]), "balance": h.on(today.isoformat()), "balance_day": h.days[-1] if h.days else None,
                    "first": span["first"], "last": span["last"], "transactions": span["n"],
                    "gap": gap and {"from": gap[0], "to": gap[1], "amount": gap[2]}})
    return out


def _counted(store: Store) -> list[tuple[dict, History]]:
    return [(a, h) for a, h in histories(store) if not a["hidden"] and a["currency"] == "USD"]


def net_worth(store: Store, today: date, days: int | None, group: str = "all", only: int | None = None) -> dict:
    kinds = {"all": tuple(GROUPS), "spending": SPENDING_KINDS, "investments": ("investment",)}.get(group, tuple(GROUPS))
    known = [(a, h) for a, h in _counted(store) if (a["kind"] in kinds if only is None else a["id"] == only) and h.first]
    if not known:
        return {"points": [], "joined": [], "change": None, "since": None}
    first = date.fromisoformat(min(h.first for _, h in known))
    start = max(first, today - timedelta(days=days)) if days else first
    step = max(1, (today - start).days // 180)
    dates = sorted({today, *(today - timedelta(days=i) for i in range(0, (today - start).days + 1, step)), start})
    points = []
    for d in dates:
        values = [v for v in (h.on(d.isoformat()) for _, h in known) if v is not None]
        points.append({"day": d.isoformat(), "amount": sum(values)})
    joined = [{"day": h.first, "name": a["name"]} for a, h in known if h.first > start.isoformat()]
    before, now = start.isoformat(), today.isoformat()
    both = [(h.on(before), h.on(now)) for _, h in known if h.on(before) is not None]
    return {"points": points, "joined": sorted(joined, key=lambda j: j["day"]), "since": before,
            "change": sum(b - a for a, b in both) if start < today else None}


def recent(store: Store, limit: int, only: int | None = None) -> list[dict]:
    """The latest day-to-day transactions, or one account's. Sweeps in and out of Fidelity's core fund are noise, so they're left out."""
    which, args = ("a.id=?", [only]) if only is not None else ("a.hidden=0 AND a.kind IN ('bank','credit')", [])
    return store.all("SELECT t.id, t.day, t.description, t.amount, t.category, t.symbol, a.name account, a.currency FROM transactions t "
                     f"JOIN accounts a ON a.id=t.account_id WHERE {which} AND instr(lower(t.description), 'core account')=0 "
                     "ORDER BY t.day DESC, t.id DESC LIMIT ?", *args, limit)


def spent(store: Store, today: date, most: int = 6) -> dict | None:
    """This month's biggest categories, or last month's while this one has none."""
    for back in (0, 1):
        s = spending(store, month_start(today, back).isoformat()[:7], today)
        rows = [{"category": c["category"], "spent": c["spent"]} for c in s["categories"] if c["spent"] > 0]
        if rows:
            return {"month": s["month"], "running": s["running"], "total": s["total"], "more": max(0, len(rows) - most), "categories": rows[:most]}
    return None


def _rows(store: Store, start: str, end: str) -> list[dict]:
    return store.all("SELECT t.id, t.day, t.description, t.amount, t.category, t.account_id, a.name account FROM transactions t "
                     "JOIN accounts a ON a.id=t.account_id WHERE a.hidden=0 AND a.currency='USD' AND a.kind IN ('bank','credit') "
                     "AND t.category<>? AND t.day>=? AND t.day<=?", TRANSFER, start, end)


def is_income(category: str, amount: int) -> bool:
    return category in INCOME or (category == NONE and amount > 0)


def month_start(d: date, back: int = 0) -> date:
    n = d.year * 12 + d.month - 1 - back
    return date(n // 12, n % 12 + 1, 1)


def cash_flow(store: Store, today: date, months: int = 12) -> list[dict]:
    """Money in and out per month across bank accounts and cards. Transfers between accounts don't count."""
    first = store.one("SELECT MIN(t.day) d FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE a.hidden=0 "
                      "AND a.currency='USD' AND a.kind IN ('bank','credit')")["d"]
    if not first:
        return []
    out = {}
    for back in range(months - 1, -1, -1):
        m = month_start(today, back).isoformat()[:7]
        if m >= first[:7]:
            out[m] = {"month": m, "in": 0, "out": 0, "partial": m == first[:7] and first[8:] != "01"}
    for r in _rows(store, month_start(today, months - 1).isoformat(), today.isoformat()):
        m = out[r["day"][:7]]
        if is_income(r["category"], r["amount"]):
            m["in"] += r["amount"]
        else:
            m["out"] -= r["amount"]
    return list(out.values())


def spending(store: Store, month: str, today: date) -> dict:
    start = date.fromisoformat(month + "-01")
    end = month_start(start, -1) - timedelta(days=1)
    totals: dict[str, int] = defaultdict(int)
    counts: dict[str, int] = defaultdict(int)
    for r in _rows(store, start.isoformat(), end.isoformat()):
        if not is_income(r["category"], r["amount"]):
            totals[r["category"]] -= r["amount"]
            counts[r["category"]] += 1
    earlier: dict[str, int] = defaultdict(int)
    flow = cash_flow(store, start, 4)
    full = [m["month"] for m in flow if m["month"] < month and not m["partial"]]
    if full:
        for r in _rows(store, full[0] + "-01", (start - timedelta(days=1)).isoformat()):
            if not is_income(r["category"], r["amount"]):
                earlier[r["category"]] -= r["amount"]
    budgets = {b["category"]: b["amount"] for b in store.all("SELECT * FROM budgets")}
    rows = [{"category": c, "spent": totals.get(c, 0), "count": counts.get(c, 0), "budget": budgets.get(c),
             "usual": round(earlier.get(c, 0) / len(full)) if full else None} for c in {*totals, *budgets}]
    rows.sort(key=lambda r: (-r["spent"], r["category"]))
    return {"month": month, "categories": rows, "total": sum(totals.values()), "usual_months": len(full),
            "running": month == today.isoformat()[:7]}


EVERY = ((7, 1, "week", 5), (14, 2, "2 weeks", 4), (30.4, 4, "month", 3), (91.3, 8, "3 months", 3), (365.2, 12, "year", 2))


# Regular payments here are bills even when the amount varies a lot, like electricity.
BILLS = {"Housing", "Utilities", "Phone & internet", "Insurance", "Education", "Taxes"}
# Buying lunch or gas on a schedule isn't a subscription.
NOT_SUBSCRIPTIONS = BILLS | {"Dining", "Groceries", "Gas & fuel", "Transport", "Shopping", "Auto", "Fees"}


def recurring(store: Store, today: date, income: bool = False) -> list[dict]:
    """Payments, or paychecks, that repeat at a steady pace for a similar amount. These are patterns, not confirmed bills."""
    groups = defaultdict(list)
    ignored = {r["payee"] for r in store.all("SELECT payee FROM ignored")}
    for r in _rows(store, (today - timedelta(days=800)).isoformat(), today.isoformat()):
        if income:
            wanted = r["amount"] > 0 and r["category"] == INCOME[0]
        else:
            wanted = r["amount"] < 0 and r["category"] != "Cash" and not is_income(r["category"], r["amount"])
        who = payee(r["description"])
        if wanted and (income or who not in ignored):
            groups[(r["account_id"], who)].append(r)
    out = []
    for who, rows in _moved(groups):
        rows.sort(key=lambda r: r["day"])
        rows = rows[-13:]
        days = [date.fromisoformat(r["day"]) for r in rows]
        gaps = [(b - a).days for a, b in zip(days, days[1:])]
        if not gaps:
            continue
        gap = median(gaps)
        for length, slack, label, least in EVERY:
            if abs(gap - length) <= slack and len(rows) >= least and sum(abs(g - length) <= slack + 1 for g in gaps) >= 0.75 * len(gaps):
                break
        else:
            continue
        if label == "2 weeks" and sum(gaps) / len(gaps) >= 14.6:  # the 1st and 15th, not every other Friday
            length, label = 365.25 / 24, "half month"
        amounts = [abs(r["amount"]) for r in rows]
        middle = median(amounts[-6:])
        if rows[-1]["category"] not in BILLS and sum(abs(a - middle) <= (0.6 if income else 0.25) * middle for a in amounts[-6:]) < 0.75 * len(amounts[-6:]):
            continue
        if (today - days[-1]).days > length + 2 * slack + 3:
            continue  # looks cancelled
        ahead, last, before = [], days[-1], days[-2]
        while not ahead or ahead[-1] <= today + timedelta(days=62):
            last, before = _next(last, label, length, before, days[-1].day), last
            ahead.append(last)
        fixed = label == "year" or 2 * sum(a == b for a, b in zip(amounts, amounts[1:])) >= len(gaps)
        same = next((i for i, a in enumerate(reversed(amounts)) if a != amounts[-1]), len(amounts))
        out.append({"payee": who, "name": " ".join(w.capitalize() for w in who.split()), "category": rows[-1]["category"], "account": rows[-1]["account"],
                    "every": label, "amount": amounts[-1], "previous": amounts[-2], "last": rows[-1]["day"], "next": ahead[0].isoformat(),
                    "ahead": [d.isoformat() for d in ahead], "subscription": fixed and rows[-1]["category"] not in NOT_SUBSCRIPTIONS,
                    # For a bill that varies, the usual amount if that's higher than the latest one.
                    "expected": amounts[-1] if fixed else max(amounts[-1], round(middle)), "varies": not fixed,
                    "changed": {"from": amounts[-same - 1], "day": rows[-same]["day"]} if fixed and same < len(amounts) else None,
                    "monthly": amounts[-1] if label == "month" else round(amounts[-1] * 365.25 / 12 / length),
                    "yearly": round(amounts[-1] * {"month": 12, "half month": 24, "3 months": 4, "year": 1}.get(label, 365.25 / length))})
    return sorted(out, key=lambda r: r["next"])


def _moved(groups: dict[tuple[int, str], list[dict]]) -> list[tuple[str, list[dict]]]:
    """Joins a payee's payments when they stop in one account and carry on in another, as when a bill moves to a new card."""
    by = defaultdict(list)
    for (_, who), rows in groups.items():
        by[who].append(sorted(rows, key=lambda r: r["day"]))
    out = []
    for who, runs in by.items():
        runs.sort(key=lambda rows: rows[0]["day"])
        if all(a[-1]["day"] < b[0]["day"] for a, b in zip(runs, runs[1:])):
            runs = [[r for rows in runs for r in rows]]
        out += [(who, rows) for rows in runs]  # two at once are two separate bills
    return out


def _next(last: date, label: str, length: float, before: date | None = None, usual: int | None = None) -> date:
    if label == "half month":
        last = before  # paid on the 5th and 20th: after the 20th comes the 5th, a month on from the last one
    months = {"month": 1, "half month": 1, "3 months": 3, "year": 12}.get(label)
    if not months:
        return last + timedelta(days=round(length))
    first = month_start(last, -months)
    end = (month_start(first, -1) - timedelta(days=1)).day
    return first.replace(day=min(last.day if label == "half month" else usual or last.day, end))


def investments(store: Store, today: date) -> dict:
    mine = [(a, h) for a, h in _counted(store) if a["kind"] == "investment"]
    # Investments held inside a debit card account still show and count here. Its cash doesn't.
    ids = {a["id"]: (a, h) for a, h in _counted(store)}
    by: dict[tuple, dict] = {}
    listed = defaultdict(int)
    for r in store.all("SELECT * FROM holdings"):
        if r["account_id"] not in ids or r["is_cash"]:
            continue
        a, _ = ids[r["account_id"]]
        usd = r["currency"] == "USD"
        value, cost = (r["value"], r["cost"]) if usd else (None, None)
        g = by.setdefault((r["symbol"], r["name"], r["currency"]), {
            "symbol": r["symbol"], "name": r["name"], "kind": r["kind"], "units": 0.0, "price": r["price"], "currency": r["currency"],
            "value": 0, "cost": 0, "accounts": []})
        g["accounts"].append(a["name"])
        g["units"] = None if g["units"] is None or r["units"] is None else g["units"] + float(r["units"])
        g["value"] = None if g["value"] is None or value is None else g["value"] + value
        g["cost"] = None if g["cost"] is None or cost is None else g["cost"] + cost
        listed[r["account_id"]] += value or 0
    total = cash = other = 0
    for a, h in mine:
        balance = h.on(today.isoformat())
        if balance is None:
            continue
        total += balance
        cash += a["cash"] or 0
        if a["source"] == "snaptrade":
            other += balance - listed[a["id"]] - (a["cash"] or 0)
    total += sum(listed[i] for i, (a, _) in ids.items() if a["kind"] != "investment")
    holdings = sorted(by.values(), key=lambda g: -(g["value"] or 0))
    for g in holdings:
        g["gain"] = g["value"] - g["cost"] if g["value"] is not None and g["cost"] else None
        g["gain_part"] = g["gain"] / abs(g["cost"]) if g["gain"] is not None else None
        g["share"] = g["value"] / total if g["value"] is not None and total > 0 else None
    paid = {month_start(today, b).isoformat()[:7]: 0 for b in range(11, -1, -1)}
    marks = ",".join("?" * len(ids)) or "NULL"
    for r in store.all(f"SELECT day, amount FROM transactions WHERE category=? AND day>=? AND day<=? AND account_id IN ({marks}) "
                       "AND account_id IN (SELECT id FROM accounts WHERE kind='investment')",
                       INCOME[1], month_start(today, 11).isoformat(), today.isoformat(), *ids):
        paid[r["day"][:7]] += r["amount"]
    known = [g for g in holdings if g["gain"] is not None]
    return {"total": total if mine or by else None, "cash": cash, "other": other if abs(other) >= 100 else 0, "holdings": holdings,
            "gain": sum(g["gain"] for g in known) if known else None, "gain_covers": len(known),
            "income": [{"month": m, "amount": v} for m, v in paid.items()]}


def overview(store: Store, today: date, days: int | None, group: str) -> dict:
    totals: dict[str, int] = {}
    left_out = []
    for a in accounts(store, today):
        if a["hidden"]:
            continue
        if a["currency"] != "USD" or a["balance"] is None:
            left_out.append({"name": a["name"], "why": "no balance yet" if a["balance"] is None else f"held in {a['currency']}"})
        else:
            totals[a["kind"]] = totals.get(a["kind"], 0) + a["balance"]
    flow = cash_flow(store, today)
    soon = (today + timedelta(days=30)).isoformat()
    unsorted_ = store.one("SELECT COUNT(*) n FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE a.hidden=0 "
                          "AND a.kind IN ('bank','credit') AND t.category=? AND t.day>=?", NONE, month_start(today, 2).isoformat())["n"]
    return {"net": sum(totals.values()) if totals else None, "left_out": left_out, "unsorted": unsorted_,
            "groups": [{"kind": k, "name": n, "amount": totals[k]} for k, n in GROUPS.items() if k in totals],
            "history": net_worth(store, today, days, group), "flow": flow,
            "bills": [b for b in recurring(store, today) if b["next"] <= soon]}
