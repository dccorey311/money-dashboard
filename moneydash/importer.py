"""Reads the files a bank lets you download: OFX, QFX and CSV."""
from __future__ import annotations

import csv
import hashlib
import html
import io
import re
from collections import Counter, defaultdict
from datetime import date, datetime

from .categories import sort_all
from .store import MoneyError, Store, cents

NAMES = {
    "day": ("date", "transaction date", "trans date", "posting date", "posted date", "post date", "date posted", "effective date", "run date"),
    "description": ("description", "payee", "transaction description", "merchant", "name", "details", "action", "transaction", "memo"),
    "amount": ("amount", "transaction amount", "amount usd"),
    "debit": ("debit", "withdrawal", "withdrawals", "amount debit", "debit amount", "money out", "charges"),
    "credit": ("credit", "deposit", "deposits", "amount credit", "credit amount", "money in", "payments"),
    "balance": ("balance", "running balance", "account balance", "ending balance", "cash balance"),
    "memo": ("memo", "notes", "extended description", "additional info"),
}
FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y", "%Y/%m/%d", "%Y%m%d", "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y", "%b-%d-%Y")


def _day(text: str) -> str | None:
    text = (text or "").strip()
    for candidate in dict.fromkeys((text, text.split(" ")[0], text.split("T")[0])):
        for f in FORMATS:
            try:
                d = datetime.strptime(candidate, f).date()
            except ValueError:
                continue
            if 1970 <= d.year <= date.today().year + 1:
                return d.isoformat()
    return None


# ---- OFX and QFX

def _tag(block: str, name: str) -> str:
    m = re.search(rf"<{name}>([^<\r\n]*)", block, re.I)
    return html.unescape(m.group(1)).strip() if m else ""


def _ofx(text: str) -> list[dict]:
    out = []
    for m in re.finditer(r"<(CCSTMTRS|STMTRS)>(.*?)(?=</\1>|<(?:CCSTMTRS|STMTRS)>|\Z)", text, re.I | re.S):
        body = m.group(2)
        rows, bad = [], 0
        for t in re.split(r"<STMTTRN>", body, flags=re.I)[1:]:
            t = re.split(r"</STMTTRN>|</BANKTRANLIST>|<LEDGERBAL>", t, flags=re.I)[0]
            day, amount = _day(_tag(t, "DTPOSTED")[:8]), cents(_tag(t, "TRNAMT"))
            if day is None or amount is None:
                bad += 1
                continue
            name, memo = _tag(t, "NAME") or _tag(t, "PAYEE"), _tag(t, "MEMO")
            text_ = name if not memo or memo.lower() in name.lower() else memo if memo.lower().startswith(name.lower()) else f"{name} {memo}"
            rows.append({"day": day, "description": text_.strip() or _tag(t, "TRNTYPE") or "No description", "amount": amount, "id": _tag(t, "FITID")})
        ledger = re.search(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|\Z)", body, re.I | re.S)
        balance = (_day(_tag(ledger.group(1), "DTASOF")[:8]), cents(_tag(ledger.group(1), "BALAMT"))) if ledger else (None, None)
        out.append({"kind": "credit" if m.group(1).upper() == "CCSTMTRS" else "bank", "mask": _tag(body, "ACCTID")[-4:],
                    "label": _tag(body, "ACCTTYPE").title(), "rows": rows, "unreadable": bad,
                    "balance": balance if None not in balance else None})
    if not out:
        raise MoneyError("That file has no bank or card statement in it.")
    return out


# ---- CSV

def _clean(s: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", " ", s.lower()).split())


def _guess(header: list[str]) -> dict[str, int]:
    cells, found = [_clean(h) for h in header], {}
    for field, names in NAMES.items():
        for n in names:
            if n in cells and cells.index(n) not in found.values():
                found[field] = cells.index(n)
                break
    return found


def _csv(text: str, columns: dict[str, int] | None, flip: bool) -> dict:
    sample = text[:8000]
    delimiter = max(",;\t", key=sample.count)
    table = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delimiter)]
    table = [r for r in table if any(r)]
    if not table:
        raise MoneyError("That file is empty.")
    # Banks often put a few lines about the account above the real header.
    start = max(range(min(len(table), 25)), key=lambda i: (len(_guess(table[i])), -i))
    header, guessed = table[start], _guess(table[start])
    use = guessed if columns is None else {k: v for k, v in columns.items() if k in NAMES and isinstance(v, int) and 0 <= v < len(header)}
    result = {"header": header, "columns": use, "sample": table[start + 1:start + 4], "rows": [], "unreadable": 0, "balance": None,
              "kind": "bank", "mask": "", "label": ""}
    if "day" not in use or "description" not in use or not ({"amount", "debit", "credit"} & use.keys()):
        result["needs_columns"] = True
        return result
    sign, running = -1 if flip else 1, []
    for r in table[start + 1:]:
        cell = lambda k: r[use[k]] if k in use and use[k] < len(r) else ""
        day = _day(cell("day"))
        if "amount" in use:
            amount = cents(cell("amount"))
        else:
            out, into = cents(cell("debit")), cents(cell("credit"))
            amount = None if out is None and into is None else abs(into or 0) - abs(out or 0)
        if day is None or amount is None:
            result["unreadable"] += 1
            continue
        words = cell("description")
        if cell("memo") and cell("memo").lower() not in words.lower():
            words = f"{words} {cell('memo')}".strip()
        result["rows"].append({"day": day, "description": words or "No description", "amount": amount * sign, "id": ""})
        running.append(cents(cell("balance")))
    result["balance"] = _latest_balance(result["rows"], running)
    return result


def _latest_balance(rows: list[dict], running: list[int | None]) -> tuple[str, int] | None:
    """The newest running balance, only when the balances add up with the amounts in one direction."""
    if len(rows) < 2 or None in running:
        return None
    pairs = range(len(rows) - 1)
    if all(running[i] - rows[i]["amount"] == running[i + 1] for i in pairs) and rows[0]["day"] >= rows[-1]["day"]:
        return rows[0]["day"], running[0]
    if all(running[i] + rows[i + 1]["amount"] == running[i + 1] for i in pairs) and rows[-1]["day"] >= rows[0]["day"]:
        return rows[-1]["day"], running[-1]
    return None


def read(text: str, columns: dict[str, int] | None = None, flip: bool = False) -> list[dict]:
    if "\x00" in text or text.lstrip()[:4] == "%PDF":
        raise MoneyError("That file type isn't supported. Download QFX, OFX or CSV from your bank instead.")
    if re.search(r"<OFX>", text, re.I):
        return _ofx(text)
    try:
        return [_csv(text.lstrip("\ufeff"), columns, flip)]
    except csv.Error:
        raise MoneyError("That file couldn't be read. Try QFX or OFX if your bank offers it.") from None


def save(store: Store, account_id: int, part: dict) -> dict:
    """Adds what isn't there yet. The same file can be imported twice, and overlapping files are fine."""
    if store.account(account_id)["source"] != "file":
        raise MoneyError("Files can only go into accounts made for files.")
    old = store.all("SELECT id, key, bank_id, day, amount FROM transactions WHERE account_id=?", account_id)
    by_key = {o["key"]: o for o in old}
    loose = defaultdict(list)
    for o in old:
        loose[(o["day"], o["amount"])].append(o)
    fresh = []
    for r in part["rows"]:
        same = by_key.get("id:" + r["id"]) if r["id"] else None
        if same and same in loose[(same["day"], same["amount"])]:
            loose[(same["day"], same["amount"])].remove(same)
        if not same:
            fresh.append(r)
    added, seen = 0, Counter()
    with store.db as db:
        for r in fresh:
            twins = [o for o in loose[(r["day"], r["amount"])] if not (r["id"] and o["bank_id"])]
            if twins:  # already here from another kind of file
                loose[(r["day"], r["amount"])].remove(twins[0])
                continue
            if r["id"]:
                key = "id:" + r["id"]
            else:
                body = f"{r['day']}|{r['amount']}|{r['description']}"
                while True:
                    seen[body] += 1
                    key = "made:" + hashlib.sha256(f"{body}|{seen[body]}".encode()).hexdigest()[:32]
                    if key not in by_key:
                        break
            added += db.execute("INSERT OR IGNORE INTO transactions(account_id, key, bank_id, day, description, amount) VALUES(?,?,?,?,?,?)",
                                (account_id, key, int(bool(r["id"])), r["day"], r["description"][:300], r["amount"])).rowcount
        if part["balance"]:
            store.set_balance(account_id, *part["balance"])
        db.execute("UPDATE accounts SET updated=? WHERE id=?", (datetime.now().astimezone().isoformat(timespec="seconds"), account_id))
    sort_all(store)
    return {"added": added, "already": len(part["rows"]) - added, "unreadable": part["unreadable"], "balance": bool(part["balance"])}
