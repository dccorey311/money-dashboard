"""Made-up accounts for trying the app out. They go through the same code as real ones."""
from __future__ import annotations

import io
import json
import random
import time
from datetime import date, timedelta
from email.utils import formatdate
from pathlib import Path

from . import importer, research, snaptrade
from .reports import month_start
from .store import Store

HOLDINGS = [("FXAIX", "Example 500 Index Fund", "mutualfund", 180.0, 214.0, 151.2), ("VTI", "Example Total Market ETF", "etf", 62.0, 331.5, 244.1),
            ("AAPL", "Example Phone Maker", "stock", 45.0, 262.3, 171.9), ("ELF", "Example Cosmetics", "stock", 60.0, 81.4, 109.7),
            ("CELH", "Example Drinks", "stock", 110.0, 47.2, 38.6), ("SCHD", "Example Dividend ETF", "etf", 210.0, 28.4, 25.9)]


class FakeSnapTrade(snaptrade.SnapTrade):
    def __init__(self, today: date):
        self.today = today

    def get(self, path: str, **_):
        if path == "/authorizations":
            return [{"id": "c1", "disabled": False, "brokerage": {"display_name": "Fidelity"}}]
        if path == "/accounts/all":
            return {"results": [{"id": i, "kind": "investment", "connection_id": "c1", "display_name": n, "masked_account_number": m,
                                 "is_paper": False, "net_value": None} for i, n, m in (("a1", "Brokerage", "****4417"), ("a2", "Roth IRA", "****9023"), ("a3", "Cash Management", "****3308"))]}
        if "/a3/" in path:
            return self._debit(path)
        first = "/a1/" in path
        mine = HOLDINGS[:4] if first else HOLDINGS[4:] + HOLDINGS[1:2]
        cash = 2315.40 if first else 640.12
        if path.endswith("/balances/v2"):
            worth = sum(u * p for _, _, _, u, p, _ in mine) + cash
            return {"net_value": {"amount": f"{worth:.2f}", "currency": "USD"}, "cash": [{"currency": "USD", "amount": f"{cash:.2f}"}]}
        if path.endswith("/positions/all"):
            rows = [{"instrument": {"kind": k, "raw_symbol": s, "symbol": s, "description": n}, "units": str(u), "price": str(p),
                     "cost_basis": str(c), "currency": "USD"} for s, n, k, u, p, c in mine]
            return {"results": rows + [{"instrument": {"kind": "mutualfund", "raw_symbol": "SPAXX", "description": "Example money market"},
                                        "units": str(cash), "price": "1", "cost_basis": "1", "currency": "USD", "cash_equivalent": True}]}
        rows = []
        for back in range(12):
            d = month_start(self.today, back) + timedelta(days=14)
            if d <= self.today:
                rows.append((d, "DIVIDEND", "Dividend received", (31 if first else 22) + (d.month % 3 == 0) * 74.15))
                if not first:
                    rows.append((d, "CONTRIBUTION", "Cash contribution", 300))
        data = [{"transaction_id": f"{path}{d}{t}", "type": t, "date": f"{d}T00:00:00Z", "description": n, "instrument": None, "amount": str(a)}
                for d, t, n, a in rows]
        return {"data": data, "pagination": {"offset": 0, "limit": 1000, "total": len(data)}}

    def _debit(self, path: str):
        cash = 1874.26
        if path.endswith("/balances/v2"):
            return {"net_value": {"amount": f"{cash}", "currency": "USD"}, "cash": [{"currency": "USD", "amount": f"{cash}"}]}
        if path.endswith("/positions/all"):
            return {"results": [{"instrument": {"kind": "mutualfund", "raw_symbol": "SPAXX", "description": "Example money market"},
                                 "units": str(cash), "price": "1", "cost_basis": "1", "currency": "USD", "cash_equivalent": True}]}
        rows = []
        for back in range(12):
            m = month_start(self.today, back)
            for n, t, text, amount in ((2, "CONTRIBUTION", "DIRECT DEPOSIT EXAMPLE CO PAYROLL", 400), (2, "BUY", "PURCHASE INTO CORE ACCOUNT", -400),
                                       (8, "WITHDRAWAL", f"DEBIT CARD PURCHASE SPROUTS #{100 + back}", -48.2 - back), (11, "DEBIT CARD", "DEBIT CARD PURCHASE IN-N-OUT", -14.85),
                                       (11, "SELL", "REDEMPTION FROM CORE ACCOUNT", 63.05), (19, "WITHDRAWAL", "DIRECT DEBIT T-MOBILE", -55), (28, "INTEREST", "INTEREST EARNED", 3.1)):
                if m + timedelta(days=n - 1) <= self.today:
                    rows.append({"transaction_id": f"cma{back}{n}{t}", "type": t, "date": f"{m + timedelta(days=n - 1)}T00:00:00Z",
                                 "description": text, "instrument": None, "amount": str(amount)})
        return {"data": rows, "pagination": {"offset": 0, "limit": 1000, "total": len(rows)}}


def _statement(kind: str, number: str, rows: list[tuple[date, str, float]], balance: float, today: date) -> str:
    items = "".join(f"<STMTTRN><TRNTYPE>OTHER<DTPOSTED>{d:%Y%m%d}<TRNAMT>{a:.2f}<FITID>{number}{i}<NAME>{n}</STMTTRN>" for i, (d, n, a) in enumerate(rows))
    tag, top = ("CCSTMTRS", "CCACCTFROM") if kind == "credit" else ("STMTRS", "BANKACCTFROM")
    return (f"<OFX><{tag}><{top}><ACCTID>{number}</{top}><BANKTRANLIST>{items}</BANKTRANLIST>"
            f"<LEDGERBAL><BALAMT>{balance:.2f}<DTASOF>{today:%Y%m%d}</LEDGERBAL></{tag}></OFX>")


def _answer(body, status: int = 200):
    r = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
    r.headers, r.status = {}, status
    return r


def fake_desk() -> research.Desk:
    """A made-up value bot and made-up headlines. Nothing is sent anywhere."""
    def grown(sales, margin, cash, shares):
        tests = [["Sales growth", 2 if sales >= .25 else 1 if sales >= .15 else 0, f"{sales:.0%} last year"],
                 ["Steady growth", 1, f"{sales * .8:.0%} a year over three years"],
                 ["Profit margin", 2 if margin >= .15 else 1 if margin >= .05 else 0, f"{margin:.0%} of sales, before interest and tax"],
                 ["Cash left over", 2 if cash >= .1 else 1 if cash > 0 else 0, f"{cash:.0%} of sales, after investment and stock pay"],
                 ["Few new shares", 2 if shares <= .01 else 1 if shares <= .03 else 0, f"share count {shares:+.1%} in a year"]]
        return {"growth_1y": sales, "margin": margin, "cash_margin": cash, "share_growth": shares, "tests": tests}

    def row(name, verdict, reason, price, low, mid, high, confidence):
        return {"checking": False, "checked": time.time() - 1500, "error": None, "growth": grown(.18, .21, .12, .004), "result": {
            "name": name, "verdict": verdict, "reason": reason, "price": price, "price_date": date.today().isoformat(), "low": low, "mid": mid, "high": high,
            "quality": 0.8, "quality_passed": True, "confidence": confidence}}
    watching = {"AAPL": row("Example Phone Maker", "Overpriced", "The price is well above the middle estimate.", 262.3, 148.0, 176.0, 205.0, "Medium"),
                "ELF": row("Example Cosmetics", "Possibly underpriced", "The price is a little below the middle estimate.", 81.4, 74.0, 96.0, 121.0, "Low")}
    briefs = {"AAPL": {"points": [
        {"topic": "competitive advantages", "point": "Customers tend to stay because its devices and services work together.", "quote": "our example products are designed to work together", "section": "Item 1", "report": "latest"},
        {"topic": "major risks", "point": "Most assembly happens in a few places, so a disruption there would hurt.", "quote": "substantially all example assembly is performed by a few partners", "section": "Item 1A", "report": "latest"},
        {"topic": "use of cash", "point": "Spare cash goes mostly to buying back shares.", "quote": "the example company repurchased shares during the year", "section": "Item 5", "report": "latest"}],
        "dropped": 1, "cost": 0.71, "filed": "2026-11-03", "model": "made-up example"}}
    titles = {"AAPL": ["Example Phone Maker sets its earnings date", "What Example Phone Maker's services growth hides"],
              "ELF": ["Example Cosmetics opens in two more countries"], "CELH": ["Example Drinks: shelf space is the story", "Example Drinks signs a new bottler"]}

    def opener(request, timeout):
        where = request.full_url.partition("//")[2].partition("/")[2]
        if "seekingalpha.com" in request.full_url:
            symbol = where.rpartition("/")[2].removesuffix(".xml")
            items = "".join(f"<item><title>{t}</title><link>https://seekingalpha.com/symbol/{symbol}</link><guid>{symbol}{n}</guid>"
                            f"<pubDate>{formatdate(time.time() - 9000 * (n * 5 + len(t) % 7 + 1))}</pubDate><sa:author_name>Example Author</sa:author_name></item>"
                            for n, t in enumerate(titles.get(symbol, [])))
            return _answer(f'<rss xmlns:sa="https://seekingalpha.com/api/1.0"><channel>{items}</channel></rss>'.encode())
        body = json.loads(request.data) if request.data else {}
        if request.get_method() == "DELETE":
            watching.pop(where.rpartition("/")[2], None)
            return _answer(b"")
        if where == "api/watchlist":
            if body:
                t = body["ticker"]
                watching[t] = row("Example Drinks" if t == "CELH" else f"Example company {t}", "Can't value", "Its profits have varied too much to estimate what it's worth.", 47.2, None, None, None, "Low")
            return _answer({"items": [{"ticker": t, **r} for t, r in watching.items()]})
        t = where.rpartition("/")[2]
        if request.method == "POST":
            briefs.setdefault(t, {**briefs["AAPL"], "points": briefs["AAPL"]["points"][1:]})
        return _answer({"ticker": t, "brief": briefs.get(t), "writing": False, "error": None, "ready": True, "spent": 0.71, "cap": 5.0})

    return research.Desk("http://demo.invalid", opener)


def build(path: Path, today: date | None = None) -> None:
    today = today or date.today()
    path.unlink(missing_ok=True)
    store, dice = Store(path), random.Random(7)
    checking, card = [], []
    for back in range(13, -1, -1):
        m = month_start(today, back)
        day = lambda n: m + timedelta(days=n - 1)
        checking += [(day(1), "RENT EXAMPLE APARTMENTS", -1850), (day(4), "SO CAL EDISON BILL PMT", -dice.uniform(70, 145)),
                     (day(6), "SOCALGAS", -dice.uniform(22, 60)), (day(5), "PAYROLL EXAMPLE CO DIR DEP", 2410), (day(20), "PAYROLL EXAMPLE CO DIR DEP", 2410),
                     (day(16), "FID BKG SVC MONEYLINE", -300), (day(12), "SPECTRUM INTERNET", -69.99 if back > 3 else -79.99),
                     (day(22), "ATM WITHDRAWAL", -60), (day(18), "GEICO INSURANCE", -128.4)]
        spent = [(day(3), "NETFLIX.COM", -17.99), (day(9), "SPOTIFY USA", -11.99), (day(14), "24 HOUR FITNESS", -45.99)]
        for name, low, high, times in (("TRADER JOES #0{}", 28, 95, 4), ("VONS #2{}", 18, 120, 3), ("CHEVRON 00{}", 34, 62, 3), ("CHIPOTLE {}", 11, 26, 4),
                                       ("STARBUCKS STORE {}", 5, 13, 5), ("AMAZON MKTPL*{}", 9, 140, 4), ("TARGET 000{}", 15, 90, 2), ("CORNER SHOP {}", 6, 30, 2)):
            spent += [(day(dice.randint(1, 28)), name.format(dice.randint(100, 999)), -dice.uniform(low, high)) for _ in range(times)]
        card += spent
        if back:
            owed = round(-sum(a for d, _, a in spent if d <= today), 2)
            n = month_start(m, -1) + timedelta(days=7)
            checking.append((n, "CREDIT CARD PAYMENT", -owed))
            card.append((n, "PAYMENT THANK YOU", owed))
    keep = lambda rows: sorted(((d, n, round(a, 2)) for d, n, a in rows if d <= today), key=lambda r: r[0])
    checking, card = keep(checking), keep(card)
    for kind, number, name, rows, balance in (("bank", "00001182", "Checking", checking, 4215.33), ("credit", "00007741", "Rewards card", card, None)):
        balance = round(sum(a for _, _, a in rows), 2) if balance is None else balance
        with store.db as db:
            aid = db.execute("INSERT INTO accounts(source,name,institution,kind,mask) VALUES('file',?,'Example Credit Union',?,?)", (name, kind, number[-4:])).lastrowid
        importer.save(store, aid, importer.read(_statement(kind, number, rows, balance, today))[0])
    with store.db as db:
        aid = db.execute("INSERT INTO accounts(source,name,kind) VALUES('manual','Car','property')").lastrowid
        store.set_balance(aid, (today - timedelta(days=430)).isoformat(), 1450000)
        store.set_balance(aid, (today - timedelta(days=60)).isoformat(), 1290000)
        for c, a in (("Groceries", 55000), ("Dining", 15000), ("Shopping", 30000), ("Gas & fuel", 16000)):
            db.execute("INSERT INTO budgets VALUES(?,?)", (c, a))
    snaptrade.sync(store, FakeSnapTrade(today), today)
    market = [dice.gauss(0.0005, 0.007) if (today - timedelta(days=back)).weekday() < 5 else 0 for back in range(400)]
    with store.db as db:
        for a in store.all("SELECT b.account_id id, b.amount, a.kind FROM balances b JOIN accounts a ON a.id=b.account_id WHERE a.source='snaptrade'"):
            worth = a["amount"]
            added = {r["day"]: r["n"] for r in store.all("SELECT day, SUM(amount) n FROM transactions WHERE account_id=? AND type='CONTRIBUTION' GROUP BY day", a["id"])}
            for back in range(399):
                gain = market[back] * 1.1 + dice.gauss(0.0001, 0.002) if a["kind"] == "investment" else dice.gauss(0, 0.007)
                worth = round(worth / (1 + gain)) - (added.get((today - timedelta(days=back)).isoformat(), 0) if a["kind"] == "investment" else 0)
                store.set_balance(a["id"], (today - timedelta(days=back + 1)).isoformat(), worth)
        close = 7400.0
        for back in range(400):
            day = today - timedelta(days=back)
            if day.weekday() < 5:
                db.execute("INSERT INTO closes VALUES(?,?)", (day.isoformat(), round(close, 2)))
            close /= 1 + market[back]
        places = {r["name"]: r["id"] for r in store.all("SELECT id, name FROM accounts")}
        for g in (("Emergency fund", 1000000, 150000, 40000, (today + timedelta(days=900)).isoformat(), places["Checking"]),
                  ("Trip to Japan", 350000, 120000, 15000, (today + timedelta(days=240)).isoformat(), places["Cash Management"])):
            db.execute("INSERT INTO goals(name, target, saved, monthly, by, account_id) VALUES(?,?,?,?,?,?)", g)
    store.close()
