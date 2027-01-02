"""The web app. It reads accounts and keeps records; it can't move money."""
from __future__ import annotations

import csv
import io
import logging
import os
import sys
from datetime import date, timedelta
from pathlib import Path

from flask import Flask, Response, abort, g, jsonify, request, session

from . import auth, importer, insights, journal, reports, research
from .categories import CATEGORIES, NONE, TRANSFER, payee, sort_all
from .snaptrade import Syncer, configured
from .store import KINDS, MoneyError, Store, cents

log = logging.getLogger("moneydash")
OPEN = {"home", "health", "static", "who", "login", "setup"}
RANGES = {"1m": 31, "3m": 91, "1y": 365, "5y": 1826, "all": None}


def create_app(db_path: Path | str, background: bool = True, demo: bool = False, make_api=None, today=date.today, desk=None) -> Flask:
    app = Flask(__name__, static_folder="static", static_url_path="/static")
    open_store = lambda: Store(db_path)
    first = open_store()
    app.config.update(MAX_CONTENT_LENGTH=12_000_000, SECRET_KEY=auth.secret_key(first), SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_NAME="money", PERMANENT_SESSION_LIFETIME=timedelta(days=7),
                      SESSION_COOKIE_SECURE=os.environ.get("HTTPS_ONLY") == "1")
    code = None if demo else auth.setup_code(first)
    sort_all(first)  # an update may bring better keywords
    first.close()
    if code:
        log.warning("Setup code for choosing your password: %s", code)
    door = auth.Door()
    if desk is None and demo:
        from .demo import fake_desk
        desk = fake_desk()
    desk = desk or research.Desk()
    syncer = app.extensions["syncer"] = Syncer(open_store, make_api)
    if background and not demo:
        syncer.start()

    def db() -> Store:
        if "store" not in g:
            g.store = open_store()
        return g.store

    def body() -> dict:
        b = request.get_json(silent=True)
        if not isinstance(b, dict):
            abort(400)
        return b

    @app.teardown_appcontext
    def close(_exc) -> None:
        if "store" in g:
            g.store.close()

    def signed_in() -> bool:
        saved = db().get("password")
        return demo or bool(saved and session.get("v") == saved["version"])

    @app.before_request
    def guard():
        # Other websites can't send JSON, PATCH or DELETE here without permission this app never gives.
        if request.method in ("POST", "PUT", "PATCH") and not request.is_json:
            abort(415)
        if request.endpoint not in OPEN and not signed_in():
            return jsonify(error="Sign in first."), 401

    @app.after_request
    def headers(r):
        r.headers["Content-Security-Policy"] = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                                                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["Cache-Control"] = "no-cache" if request.endpoint == "static" else "no-store"
        return r

    @app.errorhandler(MoneyError)
    def explain(e: MoneyError):
        return jsonify(error=str(e)), 400

    @app.get("/")
    def home():
        return app.send_static_file("index.html")

    @app.get("/health")
    def health():
        db().one("SELECT 1 FROM state LIMIT 1")
        ok = demo or not background or syncer.is_alive()
        return jsonify(ok=ok), 200 if ok else 503

    # ---- signing in

    @app.get("/api/who")
    def who():
        return jsonify(signed_in=signed_in(), new=not demo and not db().get("password"), demo=demo)

    def let_in(version: int):
        session.clear()
        session.permanent = True
        session["v"] = version
        return "", 204

    @app.post("/api/setup")
    def setup():
        b = body()
        if db().get("password"):
            raise MoneyError("A password has already been chosen.")
        door.check(lambda: auth.code_ok(db(), b.get("code")))
        return let_in(auth.set_password(db(), b.get("password")))

    @app.post("/api/login")
    def login():
        b = body()
        door.check(lambda: auth.password_ok(db(), b.get("password")))
        return let_in(db().get("password")["version"])

    @app.post("/api/logout")
    def logout():
        session.clear()
        return "", 204

    @app.post("/api/password")
    def password():
        b = body()
        if demo:
            raise MoneyError("The demo has no password.")
        door.check(lambda: auth.password_ok(db(), b.get("old")))
        return let_in(auth.set_password(db(), b.get("new")))

    # ---- pages

    @app.get("/api/overview")
    def overview():
        return jsonify({**reports.overview(db(), today(), RANGES.get(request.args.get("range"), 365), request.args.get("group", "all")),
                        "safe": insights.safe_to_spend(db(), today()), "goals": insights.goals(db(), today()),
                        "recent": reports.recent(db(), 6), "spent": reports.spent(db(), today()), "ira": insights.ira(db(), today()),
                        "sync": state()})

    @app.get("/api/goals")
    def list_goals():
        return jsonify(goals=insights.goals(db(), today()),
                       places=db().all("SELECT id, name FROM accounts WHERE hidden=0 AND currency='USD' AND kind IN ('bank','investment') ORDER BY name"))

    @app.get("/api/accounts/<int:aid>")
    def one_account(aid: int):
        db().account(aid)
        info = next(a for a in reports.accounts(db(), today()) if a["id"] == aid)
        return jsonify(account={**info, "change": insights.changes(db(), today()).get(aid)}, recent=reports.recent(db(), 15, aid),
                       history=reports.net_worth(db(), today(), RANGES.get(request.args.get("range"), 365), only=aid),
                       holdings=db().all("SELECT symbol, name, units, value, cost, currency FROM holdings WHERE account_id=? AND is_cash=0 "
                                         "ORDER BY value IS NULL, value DESC", aid))

    @app.get("/api/spending")
    def spending():
        month = request.args.get("month") or today().isoformat()[:7]
        try:
            date.fromisoformat(month + "-01")
        except ValueError:
            abort(400)
        return jsonify({**reports.spending(db(), month, today()), "recurring": reports.recurring(db(), today()),
                        "flow": reports.cash_flow(db(), today()), "choices": choices(), "summary": insights.summary(db(), month, today()),
                        "ignored": db().all("SELECT * FROM ignored ORDER BY name")})

    @app.get("/api/investments")
    def investments():
        return jsonify({**reports.investments(db(), today()),
                        "versus": insights.performance(db(), today(), RANGES.get(request.args.get("range"), None))})

    # ---- research

    def companies() -> tuple[list[dict], list[dict]]:
        return research.split(reports.investments(db(), today())["holdings"])

    def watched() -> tuple[dict[str, dict], str | None]:
        """The value bot's watchlist, and what went wrong if it couldn't be read."""
        if desk.url:
            try:
                return desk.checked(), None
            except MoneyError as e:
                return {}, str(e)
        return {}, None

    def unheld(known: dict[str, dict], stocks: list[dict]) -> list[dict]:
        mine = {s["ticker"] for s in stocks}
        return [{"ticker": t, "symbol": t.replace("-", "."), "name": (k["result"] or {}).get("name") or t.replace("-", "."), "bot": k}
                for t, k in known.items() if t not in mine and research.ticker(t) == t]

    def looked_up(t: str) -> dict:
        """Only stocks you hold or watch can be looked up, so nothing else can be sent out through here."""
        stocks = companies()[0]
        found = next((s for s in stocks if s["ticker"] == t), None)
        if not found:
            known, problem = watched()
            if problem:
                raise MoneyError(problem)
            found = next((s for s in unheld(known, stocks) if s["ticker"] == t), None)
        return found or abort(404)

    def symbol(text) -> str:
        t = research.ticker(str(text or ""))
        if not t:
            raise MoneyError("Enter a stock ticker, such as AAPL or BRK.B.")
        return t

    def price(bot: dict | None) -> float | None:
        return ((bot or {}).get("result") or {}).get("price")

    @app.get("/api/research")
    def research_page():
        stocks, others = companies()
        known, problem = watched()
        return jsonify(stocks=[{**s, "bot": known.get(s["ticker"])} for s in stocks], others=others, watching=unheld(known, stocks),
                       journal=journal.entries(db(), {t: price(k) for t, k in known.items()}),
                       connected=bool(desk.url), problem=problem, bot_url=desk.url or None)

    @app.get("/api/research/news")
    def research_news():
        one = request.args.get("ticker")
        if one:
            return jsonify(desk.headlines([looked_up(one)]))
        stocks = companies()[0]
        return jsonify(desk.headlines(stocks + unheld(watched()[0], stocks)))

    @app.post("/api/research/watch")
    def watch():
        desk.bot("POST", "/api/watchlist", {"ticker": symbol(body().get("ticker"))})
        return jsonify(ok=True)

    @app.delete("/api/research/watch/<t>")
    def unwatch(t: str):
        desk.bot("DELETE", f"/api/watchlist/{symbol(t)}")
        return jsonify(ok=True)

    @app.post("/api/research/journal")
    def write_journal():
        b = body()
        t = looked_up(symbol(b.get("ticker")))["ticker"]
        journal.add(db(), t, b.get("call"), b.get("why"), b.get("change"), price(watched()[0].get(t)), today())
        return jsonify(ok=True)

    @app.delete("/api/research/journal/<int:entry>")
    def erase_journal(entry: int):
        journal.remove(db(), entry)
        return jsonify(ok=True)

    @app.post("/api/research/check")
    def research_check():
        wanted, known, failed = body().get("tickers"), desk.checked(), {}
        if not isinstance(wanted, list):
            abort(400)
        mine = [s["ticker"] for s in companies()[0] if s["ticker"] in wanted and s["ticker"] not in known]
        for t in mine:
            try:
                desk.bot("POST", "/api/watchlist", {"ticker": t})
            except MoneyError as e:
                failed[t] = str(e)
        return jsonify(added=len(mine) - len(failed), failed=failed)

    @app.route("/api/research/brief/<t>", methods=["GET", "POST"])
    def research_brief(t: str):
        looked_up(t)
        if request.method == "POST":
            desk.bot("POST", f"/api/brief/{t}", {})
        b = desk.bot("GET", f"/api/brief/{t}")
        return jsonify({k: b.get(k) for k in ("brief", "writing", "error", "ready", "spent", "cap")})

    def choices() -> list[str]:
        used = {r["category"] for r in db().all("SELECT category FROM rules UNION SELECT category FROM transactions UNION SELECT category FROM budgets")}
        return sorted({*CATEGORIES, *used} - {NONE, TRANSFER}) + [TRANSFER, NONE]

    def picked() -> tuple[str, list]:
        a, where, args = request.args, ["a.hidden=0"], []
        if a.get("q"):
            where.append("(instr(lower(t.description), lower(?)) OR instr(lower(t.symbol), lower(?)))")
            args += [a["q"]] * 2
        if a.get("category"):
            where.append("t.category=?")
            args.append(a["category"])
        if a.get("account", "").isdigit():
            where.append("t.account_id=?")
            args.append(int(a["account"]))
        if a.get("month"):
            where.append("substr(t.day,1,7)=?")
            args.append(a["month"])
        if a.get("only") == "spending":  # what the Spending page added up
            where.append("a.kind IN ('bank','credit') AND a.currency='USD'")
            if a.get("category") == NONE:
                where.append("t.amount<=0")
        return " FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE " + " AND ".join(where), args

    @app.get("/api/transactions")
    def transactions():
        where, args = picked()
        offset = max(request.args.get("offset", 0, int), 0)
        rows = db().all("SELECT t.id, t.day, t.description, t.amount, t.category, t.by_you, t.type, t.symbol, a.name account, a.currency"
                        + where + " ORDER BY t.day DESC, t.id DESC LIMIT 100 OFFSET ?", *args, offset)
        total = db().one("SELECT COUNT(*) n, COALESCE(SUM(t.amount),0) amount" + where, *args)
        return jsonify(rows=rows, total=total["n"], amount=total["amount"], choices=choices(),
                       accounts=db().all("SELECT id, name FROM accounts WHERE hidden=0 ORDER BY name"))

    @app.get("/api/export")
    def export():
        where, args = picked()
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["Date", "Account", "Description", "Category", "Amount", "Currency"])
        safe = lambda s: "'" + s if s[:1] in "=+-@\t\r" else s  # spreadsheets run text that starts like this as a formula
        for r in db().all("SELECT t.day, a.name, t.description, t.category, t.amount, a.currency" + where + " ORDER BY t.day DESC, t.id DESC", *args):
            sign = "-" if r["amount"] < 0 else ""
            w.writerow([r["day"], safe(r["name"]), safe(r["description"]), safe(r["category"]),
                        f"{sign}{abs(r['amount']) // 100}.{abs(r['amount']) % 100:02d}", r["currency"]])
        return Response("\ufeff" + out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=transactions.csv"})

    @app.patch("/api/transactions/<int:tid>")
    def categorize(tid: int):
        b = body()
        category = clean(b.get("category"), 40)
        row = db().one("SELECT description FROM transactions WHERE id=?", tid)
        if not row:
            abort(404)
        who_ = payee(row["description"])
        with db().db as d:
            d.execute("UPDATE transactions SET category=?, by_you=1 WHERE id=?", (category, tid))
            if b.get("all"):
                d.execute("REPLACE INTO rules VALUES(?,?)", (who_, category))
        if b.get("all"):
            sort_all(db())
        return jsonify(payee=who_)

    @app.get("/api/rules")
    def rules():
        return jsonify(db().all("SELECT * FROM rules ORDER BY payee"))

    @app.delete("/api/rules")
    def forget():
        with db().db as d:
            d.execute("DELETE FROM rules WHERE payee=?", (request.args.get("payee", ""),))
        sort_all(db())
        return "", 204

    @app.put("/api/budgets")
    def budget():
        b = body()
        category, amount = clean(b.get("category"), 40), cents(b.get("amount"))
        if category in (TRANSFER, NONE) or category in reports.INCOME:
            raise MoneyError("Pick a spending category.")
        if b.get("amount") in (None, ""):
            amount = 0
        if amount is None or amount < 0:
            raise MoneyError("Enter a monthly amount, like 400.")
        with db().db as d:
            d.execute("DELETE FROM budgets WHERE category=?", (category,))
            if amount:
                d.execute("INSERT INTO budgets VALUES(?,?)", (category, amount))
        return "", 204

    @app.put("/api/ignored")
    def ignore():
        b = body()
        with db().db as d:
            d.execute("REPLACE INTO ignored VALUES(?,?)", (clean(b.get("payee"), 200), clean(b.get("name"), 200)))
        return "", 204

    @app.delete("/api/ignored")
    def notice():
        with db().db as d:
            d.execute("DELETE FROM ignored WHERE payee=?", (request.args.get("payee", ""),))
        return "", 204

    # ---- goals

    def goal(b: dict, gid: int | None = None) -> tuple:
        name, target = clean(b.get("name"), 60), cents(b.get("target"))
        if not target or target < 0:
            raise MoneyError("Enter how much you want to save, like 5000.")
        whole = bool(b.get("whole"))
        saved, monthly = (None if whole else cents(b.get("saved") or 0)), cents(b.get("monthly") or 0)
        if (saved is None and not whole) or (saved or 0) < 0 or monthly is None or monthly < 0:
            raise MoneyError("Enter amounts as numbers, like 250.")
        try:
            by = date.fromisoformat(b["by"]).isoformat() if b.get("by") else None
            place = int(b["account_id"]) if b.get("account_id") else None
        except (TypeError, ValueError):
            raise MoneyError("Check the date and the account.") from None
        if place is not None and db().account(place)["kind"] not in ("bank", "investment"):
            raise MoneyError("Choose a bank, debit card or investment account.")
        if whole and place is None:
            raise MoneyError("Choose the account whose balance counts.")
        for other in db().all("SELECT name, saved FROM goals WHERE account_id=? AND id IS NOT ?", place, gid):
            if whole or other["saved"] is None:
                raise MoneyError(f"“{other['name']}” already counts money in that account. Enter an amount for each goal instead of using the whole balance.")
        return name, target, saved, monthly, by, place

    @app.post("/api/goals")
    def add_goal():
        values = goal(body())
        with db().db as d:
            gid = d.execute("INSERT INTO goals(name, target, saved, monthly, by, account_id) VALUES(?,?,?,?,?,?)", values).lastrowid
        return jsonify(id=gid), 201

    @app.put("/api/goals/<int:gid>")
    def change_goal(gid: int):
        values = goal(body(), gid)
        with db().db as d:
            if not d.execute("UPDATE goals SET name=?, target=?, saved=?, monthly=?, by=?, account_id=? WHERE id=?", (*values, gid)).rowcount:
                abort(404)
        return "", 204

    @app.delete("/api/goals/<int:gid>")
    def delete_goal(gid: int):
        with db().db as d:
            d.execute("DELETE FROM goals WHERE id=?", (gid,))
        return "", 204

    # ---- accounts

    def clean(value, longest: int) -> str:
        s = " ".join(value.split()) if isinstance(value, str) else ""
        if not s or len(s) > longest:
            raise MoneyError(f"Enter a name of up to {longest} characters.")
        return s

    def state() -> dict:
        return {"configured": demo or configured(), "busy": syncer.busy, **(db().get("sync") or {})}

    @app.get("/api/accounts")
    def accounts():
        moved = insights.changes(db(), today())
        return jsonify(accounts=[{**a, "change": moved.get(a["id"])} for a in reports.accounts(db(), today())], kinds=KINDS, sync=state())

    def amount_for(kind: str, value) -> int:
        amount = cents(value)
        if amount is None:
            raise MoneyError("Enter the balance as a number, like 1250.00.")
        return -abs(amount) if kind in ("credit", "loan") else amount

    @app.post("/api/accounts")
    def add_account():
        b = body()
        kind = b.get("kind")
        if kind not in KINDS:
            raise MoneyError("Choose what kind of account this is.")
        amount = amount_for(kind, b.get("balance"))
        with db().db as d:
            aid = d.execute("INSERT INTO accounts(source, name, kind) VALUES('manual',?,?)", (clean(b.get("name"), 60), kind)).lastrowid
            db().set_balance(aid, today().isoformat(), amount)
        return jsonify(id=aid), 201

    @app.patch("/api/accounts/<int:aid>")
    def change_account(aid: int):
        b, row = body(), db().account(aid)
        kind = b.get("kind", row["kind"])
        if kind not in KINDS:
            raise MoneyError("Choose what kind of account this is.")
        name = clean(b["name"], 60) if "name" in b else row["name"]
        balance = None
        if b.get("balance") not in (None, ""):
            if row["source"] == "snaptrade":
                raise MoneyError("SnapTrade sets this balance.")
            balance = amount_for(kind, b["balance"])
        with db().db as d:
            d.execute("UPDATE accounts SET name=?, name_by_you=?, kind=?, kind_by_you=?, hidden=? WHERE id=?",
                      (name, int(row["name_by_you"] or name != row["name"]), kind,
                       int(row["kind_by_you"] or (row["source"] == "snaptrade" and kind != row["kind"])),
                       int(bool(b.get("hidden", row["hidden"]))), aid))
            if balance is not None:
                db().set_balance(aid, today().isoformat(), balance)
        if kind != row["kind"]:
            sort_all(db())
        return "", 204

    @app.delete("/api/accounts/<int:aid>")
    def delete_account(aid: int):
        if db().account(aid)["source"] == "snaptrade":
            raise MoneyError("Disconnect it in your SnapTrade dashboard first, or hide it here. Otherwise it would come straight back.")
        with db().db as d:
            d.execute("DELETE FROM accounts WHERE id=?", (aid,))
        return "", 204

    @app.post("/api/import/read")
    def import_read():
        b = body()
        if demo:
            raise MoneyError("The demo has no login, so it doesn't take real files.")
        parts = importer.read(str(b.get("text") or ""), b.get("columns") if isinstance(b.get("columns"), dict) else None, bool(b.get("flip")))
        out = []
        for p in parts:
            days = sorted(r["day"] for r in p["rows"])
            match = db().one("SELECT id FROM accounts WHERE source='file' AND mask=? AND kind=?", p["mask"], p["kind"]) if p["mask"] else None
            out.append({**{k: p.get(k) for k in ("kind", "mask", "label", "unreadable", "balance", "header", "columns", "sample", "needs_columns")},
                        "count": len(days), "first": days[0] if days else None, "last": days[-1] if days else None,
                        "in": sum(r["amount"] for r in p["rows"] if r["amount"] > 0), "out": -sum(r["amount"] for r in p["rows"] if r["amount"] < 0),
                        "rows": p["rows"][:5], "account": match and match["id"]})
        return jsonify(parts=out, accounts=db().all("SELECT id, name, kind FROM accounts WHERE source='file' ORDER BY name"))

    @app.post("/api/import")
    def import_save():
        b = body()
        if demo:
            raise MoneyError("The demo has no login, so it doesn't take real files.")
        parts = importer.read(str(b.get("text") or ""), b.get("columns") if isinstance(b.get("columns"), dict) else None, bool(b.get("flip")))
        targets, results = b.get("targets"), []
        if not isinstance(targets, list) or len(targets) != len(parts) or not all(t is None or isinstance(t, dict) for t in targets):
            raise MoneyError("Choose where each account in the file should go.")
        for part, target in zip(parts, targets):
            if target is None:
                continue
            if part.get("needs_columns") or not (part["rows"] or part["balance"]):
                raise MoneyError("No transactions could be read. Check which column is which.")
            kind = target.get("kind")
            if target.get("account"):
                aid = db().account(int(target["account"]))["id"]
                kind = db().account(aid)["kind"]
            else:
                if kind not in ("bank", "credit"):
                    raise MoneyError("Choose bank account or credit card.")
                with db().db as d:
                    aid = d.execute("INSERT INTO accounts(source, name, institution, kind, mask) VALUES('file',?,?,?,?)",
                                    (clean(target.get("name"), 60), " ".join(str(target.get("institution") or "").split())[:60], kind, part["mask"])).lastrowid
            if part["balance"] and kind == "credit" and target.get("owed", True):
                part["balance"] = (part["balance"][0], -abs(part["balance"][1]))  # some banks write what you owe as a plus
            results.append({"account": db().account(aid)["name"], **importer.save(db(), aid, part)})
        return jsonify(results=results)

    @app.post("/api/sync")
    def sync_now():
        if demo:
            raise MoneyError("The demo isn't connected to anything.")
        if not configured():
            raise MoneyError("Add your SnapTrade key first. The steps are on the Manage accounts page.")
        syncer.wake.set()
        return "", 202

    return app


def load_env(path: Path = Path(".env")) -> None:
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.lstrip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def main() -> None:
    from waitress import serve
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env()
    folder = Path(os.environ.get("MONEY_DATA", "data"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "money.sqlite3"
    if sys.argv[1:] == ["reset-password"]:
        store = Store(path)
        print("Every device is signed out. Open the app and use this setup code:", auth.reset(store))
        store.close()
        return
    demo = sys.argv[1:] == ["demo"]
    if demo:
        from .demo import build
        path = folder / "demo.sqlite3"
        build(path)
    host = "127.0.0.1" if demo else os.environ.get("HOST", "127.0.0.1")
    serve(create_app(path, demo=demo), host=host, port=int(os.environ.get("PORT", "8091")), threads=6)


if __name__ == "__main__":
    main()
