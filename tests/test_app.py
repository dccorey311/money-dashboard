import json
import urllib.error
from datetime import date
from io import BytesIO

import pytest

from moneydash import auth, importer, reports, snaptrade
from moneydash.categories import automatic, payee, sort_all
from moneydash.demo import FakeSnapTrade, build
from moneydash.store import MoneyError, Store, cents
from moneydash.web import create_app

TODAY = date(2026, 12, 29)


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.sqlite3")
    yield s
    s.close()


def account(store, kind="bank", source="file", name="Checking"):
    with store.db as db:
        return db.execute("INSERT INTO accounts(source,name,kind) VALUES(?,?,?)", (source, name, kind)).lastrowid


def add(store, aid, *rows):
    with store.db as db:
        for i, (day, text, amount) in enumerate(rows):
            n = db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            db.execute("INSERT INTO transactions(account_id,key,day,description,amount) VALUES(?,?,?,?,?)", (aid, f"k{n}", day, text, amount))
    sort_all(store)


def categories(store):
    return [r["category"] for r in store.all("SELECT category FROM transactions ORDER BY id")]


# ---- amounts, payees and categories

@pytest.mark.parametrize("text,want", [("1,234.50", 123450), ("$-3", -300), ("(12.00)", -1200), ("-$0.07", -7), ("5-", -500), ("0.1", 10),
                                       (84213.55, 8421355), ("", None), ("n/a", None), (None, None), ("nan", None), ("1e40", None)])
def test_cents(text, want):
    assert cents(text) == want


def test_payee_ignores_store_numbers():
    assert payee("TRADER JOE'S #0123 12/04") == payee("POS PURCHASE TRADER JOE'S #0987") == "trader joe's"
    assert payee("24 HOUR FITNESS 00812") == "24 hour fitness"
    assert payee("12345") == "12345"


@pytest.mark.parametrize("text,amount,want", [
    ("VONS #2210", -500, "Groceries"), ("UBER EATS", -500, "Dining"), ("UBER TRIP", -500, "Transport"), ("COSTCO GAS", -500, "Gas & fuel"),
    ("COSTCO WHSE", -500, "Groceries"), ("ONLINE TRANSFER TO SAVINGS", -500, "Transfer"), ("PAYROLL ACME", 500, "Income"),
    ("SOME NEW PLACE", -500, "Uncategorized"), ("BARNES", -500, "Uncategorized"), ("CROSSROADS", -500, "Uncategorized")])
def test_keywords(text, amount, want):
    assert automatic(text, amount) == want


def test_broker_activity_is_never_spending():
    assert automatic("Bought AAPL", -500, "investment", "BUY") == "Transfer"
    assert automatic("TARGET", -500, "investment", "WITHDRAWAL") == "Transfer"
    assert automatic("TARGET", -500, "bank", "WITHDRAWAL") == "Shopping"  # a Fidelity cash account used as a bank account
    assert automatic("Div", 500, "investment", "DIVIDEND") == "Interest & dividends"


def test_transfers_pair_up_only_across_accounts(store):
    a, b = account(store), account(store, "credit", name="Card")
    add(store, a, ("2026-12-01", "VISA PYMT", -50000), ("2026-12-01", "MYSTERY SHOP", -2000))
    add(store, b, ("2026-12-03", "RECEIVED", 50000), ("2026-12-02", "MYSTERY REFUND", 2000))
    assert categories(store) == ["Transfer", "Uncategorized", "Transfer", "Uncategorized"]


def test_my_choices_win(store):
    a = account(store)
    add(store, a, ("2026-12-01", "VONS 1", -100), ("2026-12-02", "VONS 2", -100))
    with store.db as db:
        db.execute("UPDATE transactions SET category='Party', by_you=1 WHERE description='VONS 1'")
        db.execute("INSERT INTO rules VALUES('vons','Food')")
    sort_all(store)
    assert categories(store) == ["Party", "Food"]


# ---- balances

def test_balance_rolls_both_ways_from_a_statement(store):
    a = account(store)
    add(store, a, ("2026-12-01", "x", -1000), ("2026-12-10", "x", 500), ("2026-12-20", "x", -200))
    store.set_balance(a, "2026-12-10", 10000)
    h = reports.histories(store)[0][1]
    assert [h.on(d) for d in ("2026-11-29", "2026-11-30", "2026-12-01", "2026-12-10", "2026-12-29")] == [None, 10500, 9500, 10000, 9800]
    assert h.gap() is None
    store.set_balance(a, "2026-12-20", 9700)
    assert reports.histories(store)[0][1].gap() == ("2026-12-10", "2026-12-20", -100)


def test_added_accounts_are_not_gains(store):
    a, b = account(store, "property", "manual", "Car"), account(store, "property", "manual", "House")
    store.set_balance(a, "2026-12-01", 1000)
    store.set_balance(a, "2026-12-20", 1500)
    store.set_balance(b, "2026-12-15", 900000)
    n = reports.net_worth(store, TODAY, 91)
    assert n["points"][-1]["amount"] == 901500 and n["change"] == 500
    assert n["joined"] == [{"day": "2026-12-15", "name": "House"}]


def test_accounts_without_a_usable_balance_are_named(store):
    account(store, name="Empty")
    e = account(store, "investment", "manual", "Euro")
    store.db.execute("UPDATE accounts SET currency='EUR' WHERE id=?", (e,))
    store.set_balance(e, "2026-12-01", 5000)
    o = reports.overview(store, TODAY, 365, "all")
    assert o["net"] is None and {x["name"]: x["why"] for x in o["left_out"]} == {"Empty": "no balance yet", "Euro": "held in EUR"}


# ---- spending

def test_month_totals_leave_out_transfers_and_net_refunds(store):
    a = account(store)
    add(store, a, ("2026-11-01", "VONS", -4000), ("2026-12-01", "PAYROLL", 100000), ("2026-12-02", "VONS", -5000), ("2026-12-03", "VONS REFUND", 1000),
        ("2026-12-04", "TRANSFER TO SAVINGS", -9000), ("2026-12-05", "ODD THING", 700), ("2026-12-06", "ODD THING TWO", -300))
    last = reports.cash_flow(store, TODAY)[-1]
    assert (last["in"], last["out"]) == (100700, 4300)
    s = reports.spending(store, "2026-12", TODAY)
    assert s["total"] == 4300 == last["out"]
    assert {c["category"]: (c["spent"], c["usual"]) for c in s["categories"]} == {"Groceries": (4000, 4000), "Uncategorized": (300, 0)}


def test_repeating_payments(store):
    a = account(store)
    add(store, a, *[(f"2026-{m:02}-28", "NETFLIX.COM", -1799 - 200 * (m == 12)) for m in range(8, 13)],
        *[(f"2026-{m:02}-10", "OLD GYM", -3000) for m in range(3, 8)], *[(f"2026-12-{d:02}", "CORNER SHOP", -d * 100) for d in (2, 3, 9, 25)])
    r = reports.recurring(store, TODAY)
    assert [(x["name"], x["every"], x["amount"], x["previous"], x["next"]) for x in r] == [("Netflix.com", "month", 1999, 1799, "2027-01-28")]


def test_next_date_in_short_months():
    assert reports._next(date(2027, 1, 31), "month", 30.4) == date(2027, 2, 28)
    assert reports._next(date(2028, 2, 29), "year", 365.2) == date(2029, 2, 28)


# ---- files

QFX = """OFXHEADER:100
<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>USD<BANKACCTFROM><BANKID>1<ACCTID>99001234<ACCTTYPE>CHECKING</BANKACCTFROM>
<BANKTRANLIST><DTSTART>20261201
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261202120000[-8:PST]<TRNAMT>-12.34<FITID>A1<NAME>VONS &amp; CO<MEMO>STORE 12</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261202<TRNAMT>-12.34<FITID>A2<NAME>VONS</STMTTRN>
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>bad<TRNAMT>-1<FITID>A3<NAME>BROKEN</STMTTRN>
</BANKTRANLIST><LEDGERBAL><BALAMT>500.00<DTASOF>20261203</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"""


def test_qfx():
    p, = importer.read(QFX)
    assert (p["kind"], p["mask"], p["balance"], p["unreadable"]) == ("bank", "1234", ("2026-12-03", 50000), 1)
    assert [(r["day"], r["amount"], r["description"]) for r in p["rows"]] == [("2026-12-02", -1234, "VONS & CO STORE 12"), ("2026-12-02", -1234, "VONS")]


def test_csv_with_preamble_and_split_columns():
    p, = importer.read('Account,Checking\n\nPosting Date,Description,Withdrawals,Deposits,Balance\n12/03/2026,"Pay, Inc",,100.00,$190.00\n12/02/2026,Shop,10.00,,$90.00\n')
    assert [(r["day"], r["amount"]) for r in p["rows"]] == [("2026-12-03", 10000), ("2026-12-02", -1000)]
    assert p["balance"] == ("2026-12-03", 19000)


def test_csv_balance_is_only_used_when_it_adds_up():
    assert importer.read("Date,Description,Amount,Balance\n12/02/2026,a,5,10\n12/01/2026,b,5,99\n")[0]["balance"] is None


def test_unknown_csv_asks_for_columns():
    text = "When,What,How much\n2026-12-01,Shop,-5\n"
    assert importer.read(text)[0]["needs_columns"]
    p, = importer.read(text, {"day": 0, "description": 1, "amount": 2}, flip=True)
    assert [r["amount"] for r in p["rows"]] == [500]


@pytest.mark.parametrize("text", ["%PDF-1.7 x", "", "<OFX></OFX>"])
def test_unusable_files_are_explained(text):
    with pytest.raises(MoneyError):
        importer.read(text)


def test_importing_again_adds_nothing(store):
    a = account(store)
    first = importer.save(store, a, importer.read(QFX)[0])
    assert first["added"] == 2  # two real purchases for the same amount on one day
    assert importer.save(store, a, importer.read(QFX)[0])["added"] == 0
    text = "Date,Description,Amount\n12/02/2026,Vons,-12.34\n12/02/2026,Vons,-12.34\n12/02/2026,Vons,-12.34\n12/05/2026,New,-1\n"
    assert importer.save(store, a, importer.read(text)[0])["added"] == 2  # a third purchase and a new day
    assert importer.save(store, a, importer.read(text)[0])["added"] == 0


# ---- SnapTrade

def test_signature_matches_the_documented_method():
    import base64, hashlib, hmac
    body = '{"content":null,"path":"/accounts/all","query":"clientId=me&timestamp=1"}'
    assert snaptrade.sign("key", "/accounts/all", "clientId=me&timestamp=1") == base64.b64encode(hmac.new(b"key", body.encode(), hashlib.sha256).digest()).decode()


class Reply(BytesIO):
    pass


def test_client_only_reads_waits_when_told_and_never_shows_the_key():
    calls, waits = [], []

    def opener(request, timeout):
        calls.append(request)
        if len(calls) == 1:
            raise urllib.error.HTTPError(request.full_url, 429, "", {"Retry-After": "7"}, None)
        if len(calls) == 2:
            return Reply(b"[1]")
        raise urllib.error.HTTPError(request.full_url, 401, "", {}, None)
    api = snaptrade.SnapTrade("me", "SECRET", opener, waits.append)
    assert api.get("/authorizations") == [1] and waits == [7]
    with pytest.raises(MoneyError) as e:
        api.get("/authorizations")
    assert "SECRET" not in str(e.value) and all(c.get_method() == "GET" and "SECRET" not in c.full_url for c in calls)


def test_pages_are_followed():
    api = snaptrade.SnapTrade("a", "b")
    seen = []
    api.get = lambda path, offset, **k: seen.append((offset, k.get("startDate"))) or {"data": [{}] * (2 if offset < 4 else 1), "pagination": {"total": 5}}
    rows, complete = api.transactions("x", "2026-01-01")
    assert len(rows) == 5 and complete and seen == [(0, "2026-01-01"), (2, "2026-01-01"), (4, "2026-01-01")]


def test_holding_values():
    base = {"units": "2", "price": "3.5", "cost_basis": "3", "currency": "USD"}
    assert snaptrade.holding({**base, "instrument": {"kind": "stock", "symbol": "A"}})["value"] == 700
    assert snaptrade.holding({**base, "instrument": {"kind": "option", "symbol": "A", "multiplier": "100"}})["value"] == 70000
    assert snaptrade.holding({**base, "instrument": {"kind": "bond", "symbol": "A"}})["value"] is None  # price basis isn't stated
    assert snaptrade.holding({**base, "price": None, "instrument": {"kind": "stock"}})["value"] is None


def test_sync_twice_keeps_one_copy_and_my_edits(store):
    api = FakeSnapTrade(TODAY)
    assert snaptrade.sync(store, api, TODAY)["ok"]
    n = store.one("SELECT COUNT(*) n FROM transactions")["n"]
    store.db.execute("UPDATE accounts SET name='Mine', name_by_you=1 WHERE external_id='a1'")
    store.db.execute("UPDATE transactions SET category='Income', by_you=1 WHERE id=(SELECT MIN(id) FROM transactions)")
    store.db.commit()
    snaptrade.sync(store, api, TODAY)
    assert store.one("SELECT COUNT(*) n FROM transactions")["n"] == n
    assert store.one("SELECT name FROM accounts WHERE external_id='a1'")["name"] == "Mine"
    assert store.one("SELECT COUNT(*) n FROM transactions WHERE by_you=1")["n"] == 1


def test_sweep_fund_is_not_counted_twice(store):
    snaptrade.sync(store, FakeSnapTrade(TODAY), TODAY)
    i = reports.investments(store, TODAY)
    assert i["other"] == 0 and i["total"] == i["cash"] + sum(h["value"] for h in i["holdings"])
    assert "SPAXX" not in [h["symbol"] for h in i["holdings"]]


def test_a_failed_account_keeps_its_old_figures(store):
    api = FakeSnapTrade(TODAY)
    snaptrade.sync(store, api, TODAY)
    before = store.all("SELECT * FROM holdings"), store.all("SELECT * FROM balances")
    real = api.get

    def broken(path, **k):
        if path.endswith("/transactions"):
            raise MoneyError("down")
        return real(path, **k)
    api.get = broken
    r = snaptrade.sync(store, api, TODAY)
    assert not r["ok"] and (store.all("SELECT * FROM holdings"), store.all("SELECT * FROM balances")) == before


def test_disabled_and_missing_accounts_are_reported(store):
    api = FakeSnapTrade(TODAY)
    snaptrade.sync(store, api, TODAY)
    api.get = lambda path, **k: [{"id": "c1", "disabled": True, "brokerage": {"display_name": "Fidelity"}}] if path == "/authorizations" else {"results": []}
    text = " ".join(snaptrade.sync(store, api, TODAY)["problems"])
    assert "Fidelity needs to be reconnected" in text and "no longer lists Roth IRA" in text


# ---- the web app

@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("SNAPTRADE_CLIENT_ID", raising=False)
    return create_app(tmp_path / "web.sqlite3", background=False, today=lambda: TODAY)


def code(app, tmp_path):
    s = Store(tmp_path / "web.sqlite3")
    try:
        return auth.setup_code(s)
    finally:
        s.close()


@pytest.fixture
def client(app, tmp_path):
    c = app.test_client()
    assert c.post("/api/setup", json={"code": code(app, tmp_path), "password": "correct horse"}).status_code == 204
    return c


def test_everything_needs_a_password(app):
    c = app.test_client()
    open_ = {"/", "/health", "/api/who", "/api/login", "/api/setup", "/static/<path:filename>"}
    for rule in app.url_map.iter_rules():
        if rule.rule in open_:
            continue
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            path = rule.rule.replace("<int:tid>", "1").replace("<int:aid>", "1").replace("<int:gid>", "1")
            assert c.open(path, method=method, json={}).status_code == 401, (method, path)


def test_setup_needs_the_code_and_happens_once(app, tmp_path):
    c = app.test_client()
    assert c.post("/api/setup", json={"code": "nope", "password": "correct horse"}).status_code == 400
    assert c.post("/api/setup", json={"code": code(app, tmp_path), "password": "short"}).status_code == 400
    assert c.post("/api/setup", json={"code": code(app, tmp_path), "password": "correct horse"}).status_code == 204
    assert c.get("/api/overview").status_code == 200
    assert app.test_client().post("/api/setup", json={"code": "", "password": "another one here"}).status_code == 400


def test_guessing_is_slowed_and_the_cookie_is_locked_down(app, client):
    c = app.test_client()
    cookie = c.post("/api/login", json={"password": "correct horse"}).headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    for _ in range(5):
        c.post("/api/login", json={"password": "wrong"})
    assert "Too many" in c.post("/api/login", json={"password": "correct horse"}).json["error"]


def test_new_password_signs_out_other_devices(app, client):
    other = app.test_client()
    other.post("/api/login", json={"password": "correct horse"})
    assert client.post("/api/password", json={"old": "correct horse", "new": "battery staple"}).status_code == 204
    assert client.get("/api/overview").status_code == 200 and other.get("/api/overview").status_code == 401


def test_other_sites_cannot_post(client):
    assert client.post("/api/logout", data="{}", content_type="text/plain").status_code == 415


def test_import_sort_budget_and_export(client):
    p = client.post("/api/import/read", json={"text": QFX}).json["parts"][0]
    assert p["count"] == 2 and p["account"] is None
    r = client.post("/api/import", json={"text": QFX, "targets": [{"name": "=Checking", "kind": "bank"}]}).json["results"][0]
    assert r["added"] == 2 and r["balance"]
    assert client.post("/api/import/read", json={"text": QFX}).json["parts"][0]["account"]  # recognised next time
    rows = client.get("/api/transactions?q=vons").json["rows"]
    assert client.patch(f"/api/transactions/{rows[0]['id']}", json={"category": "Party", "all": True}).json == {"payee": "vons"}
    assert client.put("/api/budgets", json={"category": "Party", "amount": "20"}).status_code == 204
    row = next(c for c in client.get("/api/spending").json["categories"] if c["category"] == "Party")
    assert row["budget"] == 2000 and row["spent"] == 1234
    text = client.get("/api/export").data.decode("utf-8-sig")
    assert "'=Checking" in text and "-12.34" in text


def test_card_balance_counts_as_debt(client):
    text = QFX.replace("STMTRS>", "CCSTMTRS>").replace("BANKACCTFROM", "CCACCTFROM")
    client.post("/api/import", json={"text": text, "targets": [{"name": "Card", "kind": "credit"}]})
    assert client.get("/api/accounts").json["accounts"][0]["balance"] == -50000


def test_manual_accounts(client):
    aid = client.post("/api/accounts", json={"name": "Car loan", "kind": "loan", "balance": "9,000"}).json["id"]
    assert client.get("/api/overview").json["net"] == -900000
    assert client.patch(f"/api/accounts/{aid}", json={"hidden": True}).status_code == 204
    assert client.get("/api/overview").json["net"] is None
    assert client.delete(f"/api/accounts/{aid}").status_code == 204
    assert client.post("/api/accounts", json={"name": "x", "kind": "loan", "balance": "lots"}).status_code == 400


def test_demo_takes_no_real_data(tmp_path):
    build(tmp_path / "d.sqlite3", TODAY)
    c = create_app(tmp_path / "d.sqlite3", demo=True, today=lambda: TODAY).test_client()
    for path in ("overview", "spending", "investments", "transactions", "accounts"):
        assert c.get(f"/api/{path}").status_code == 200
    assert c.post("/api/import", json={"text": QFX, "targets": [{}]}).status_code == 400


# ---- a Fidelity Cash Management account used for its debit card

@pytest.mark.parametrize("text,type_,amount,want", [
    ("DEBIT CARD PURCHASE VONS #2210", "WITHDRAWAL", -5000, "Groceries"),
    ("DEBIT CARD PURCHASE VONS #2210", "DEBIT CARD", -5000, "Groceries"),  # a label SnapTrade passes through from Fidelity
    ("DEBIT CARD PURCHASE NEW PLACE", "SOMETHING ELSE", -5000, "Uncategorized"),
    ("DIRECT DEPOSIT ACME PAYROLL", "CONTRIBUTION", 5000, "Income"),
    ("DIRECT DEBIT SO CAL EDISON", "TRANSFER", -5000, "Utilities"),
    ("MOVED BETWEEN ACCOUNTS", "TRANSFER", -5000, "Transfer"),
    ("REDEMPTION FROM CORE ACCOUNT", "SELL", 5000, "Transfer"),
    ("REDEMPTION FROM CORE ACCOUNT", "", 5000, "Transfer"),
    ("REINVESTMENT", "REI", -5, "Transfer"),
    ("INTEREST EARNED", "INTEREST", 5, "Interest & dividends")])
def test_debit_account_sorting(text, type_, amount, want):
    assert automatic(text, amount, "bank", type_) == want


@pytest.mark.parametrize("text", ["DIRECT DEBIT CARDMEMBER SERV WEB PYMT", "DIRECT DEBIT ELAN FINCL SVS", "DIRECT DEBIT FIDELITY REWARDS VISA"])
def test_card_autopay_is_not_spending(store, text):
    cma, card = account(store), account(store, "credit", name="Visa")
    add(store, card, ("2026-12-03", "VONS 1", -5297))
    add(store, cma, ("2026-12-20", text, -5297))  # the card's own side of the payment hasn't been imported
    assert reports.spending(store, "2026-12", TODAY)["total"] == 5297


def test_cash_back_is_income():
    assert automatic("DIRECT DEPOSIT ELAN CARDSVCS REDEMPTION", 2500, "bank") == "Income"


def test_cash_management_becomes_a_debit_account(store):
    snaptrade.sync(store, FakeSnapTrade(TODAY), TODAY)
    kinds = {r["name"]: r["kind"] for r in store.all("SELECT name, kind FROM accounts")}
    assert kinds == {"Brokerage": "investment", "Roth IRA": "investment", "Cash Management": "bank"}
    s = {c["category"]: c["spent"] for c in reports.spending(store, "2026-12", TODAY)["categories"]}
    assert s == {"Groceries": 4820, "Dining": 1485, "Phone & internet": 5500}
    month = reports.cash_flow(store, TODAY)[-1]
    assert (month["in"], month["out"]) == (40310, 11805)  # sweeps in and out of the core fund count as neither
    o = reports.overview(store, TODAY, 365, "all")
    assert {g["kind"]: g["amount"] for g in o["groups"]}["bank"] == 187426
    assert len(o["history"]["points"]) == 1  # no invented history before the first day


def test_my_choice_of_kind_survives_an_update(store):
    api = FakeSnapTrade(TODAY)
    snaptrade.sync(store, api, TODAY)
    with store.db as db:
        db.execute("UPDATE accounts SET kind='investment', kind_by_you=1 WHERE name='Cash Management'")
    snaptrade.sync(store, api, TODAY)
    assert store.one("SELECT kind FROM accounts WHERE name='Cash Management'")["kind"] == "investment"
    assert not reports.spending(store, "2026-12", TODAY)["categories"]


def test_funds_inside_the_debit_account_count_as_investments(store):
    snaptrade.sync(store, FakeSnapTrade(TODAY), TODAY)
    before = reports.investments(store, TODAY)["total"]
    aid = store.one("SELECT id FROM accounts WHERE name='Cash Management'")["id"]
    with store.db as db:
        db.execute("INSERT INTO holdings VALUES(?,'XYZ','Fund','etf','1','500',50000,50000,'USD',0)", (aid,))
    i = reports.investments(store, TODAY)
    assert i["total"] == before + 50000 and sum(h["share"] for h in i["holdings"]) <= 1
