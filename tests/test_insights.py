from datetime import date, datetime, timedelta, timezone
from io import BytesIO

import pytest

from moneydash import insights, market, reports
from moneydash.demo import build
from moneydash.store import Store
from moneydash.web import create_app

from .test_app import account, add, app, client, code, store  # noqa: F401

TODAY = date(2026, 12, 29)


def balance(store, aid, *pairs):
    with store.db:
        for day, amount in pairs:
            store.set_balance(aid, day, amount)


def goal(store, name="Trip", target=100000, saved=None, monthly=0, by=None, aid=None):
    with store.db as db:
        db.execute("INSERT INTO goals(name,target,saved,monthly,by,account_id) VALUES(?,?,?,?,?,?)", (name, target, saved, monthly, by, aid))


# ---- regular payments and paychecks

def find(store, name, **k):
    return next((r for r in reports.recurring(store, TODAY, **k) if name in r["payee"]), None)


def test_paid_on_the_5th_and_20th(store):
    a = account(store)
    add(store, a, *[(f"2026-{m:02d}-{d:02d}", "ACME PAYROLL", 200000) for m in (10, 11, 12) for d in (5, 20)])
    p = find(store, "acme", income=True)
    assert p["every"] == "half month" and p["ahead"][:3] == ["2027-01-05", "2027-01-20", "2027-02-05"] and p["yearly"] == 4800000


def test_paid_every_other_friday(store):
    a = account(store)
    days = [date(2026, 12, 18) - timedelta(days=14 * i) for i in range(6)]
    add(store, a, *[(d.isoformat(), "ACME PAYROLL", 200000 + i * 9000) for i, d in enumerate(days)])
    p = find(store, "acme", income=True)
    assert p["every"] == "2 weeks" and p["ahead"][:2] == ["2027-01-01", "2027-01-15"]


def test_a_bill_on_the_31st_stays_on_the_31st(store):
    a = account(store)
    add(store, a, *[(d, "NETFLIX", -1799) for d in ("2026-08-31", "2026-09-30", "2026-10-31", "2026-11-30")], ("2026-12-29", "OTHER", -1))
    add(store, a, ("2026-12-31", "NETFLIX", -1799))
    r = next(r for r in reports.recurring(store, date(2027, 1, 2)))
    assert r["ahead"][:2] == ["2027-01-31", "2027-02-28"] and r["ahead"][2] == "2027-03-31"


def test_price_rise_is_dated_and_varying_bills_have_none(store):
    a = account(store)
    add(store, a, *[(f"2026-{m:02d}-03", "NETFLIX", -1549 if m < 11 else -1799) for m in range(6, 13)],
        *[(f"2026-{m:02d}-04", "SO CAL EDISON", -10000 - m * 111) for m in range(6, 13)])
    n, e = find(store, "netflix"), find(store, "edison")
    assert n["changed"] == {"from": 1549, "day": "2026-11-03"} and n["subscription"] and n["yearly"] == 1799 * 12
    assert e["changed"] is None and not e["subscription"]


def test_a_bill_that_swings_still_counts_but_lunch_is_no_subscription(store):
    a = account(store)
    add(store, a, *[(f"2026-{m:02d}-04", "SO CAL EDISON", -v) for m, v in ((8, 14000), (9, 15000), (10, 13000), (11, 7000), (12, 6000))],
        *[(f"2026-{m:02d}-11", "IN-N-OUT", -1485) for m in (10, 11, 12)])
    e, lunch = find(store, "edison"), find(store, "in-n-out")
    assert e["amount"] == 6000 and e["expected"] == 13000 and e["varies"] and not lunch["subscription"]
    balance(store, a, ("2026-12-29", 100000))
    assert insights.safe_to_spend(store, TODAY)["due"] == 13000 + 1485


def test_a_bill_that_moves_to_another_account_is_still_one_bill(store):
    a, b = account(store), account(store, "credit", name="Visa")
    add(store, a, *[(f"2026-{m:02d}-03", "NETFLIX", -1799) for m in (9, 10, 11)])
    add(store, b, ("2026-12-03", "NETFLIX.COM", -1799))
    assert find(store, "netflix") is None  # a different wording is a different payee
    add(store, b, ("2026-12-04", "NETFLIX", -1799))
    r = [r for r in reports.recurring(store, TODAY) if r["payee"] == "netflix"]
    assert len(r) == 1 and r[0]["account"] == "Visa" and r[0]["next"] == "2027-01-04"


def test_the_same_payee_in_two_accounts_at_once_stays_two_bills(store):
    a, b = account(store), account(store, "credit", name="Visa")
    for i in (a, b):
        add(store, i, *[(f"2026-{m:02d}-03", "NETFLIX", -1799) for m in (9, 10, 11, 12)])
    assert len(reports.recurring(store, TODAY)) == 2


# ---- safe to spend

def test_safe_to_spend_adds_up(store):
    a, c = account(store), account(store, "credit", name="Card")
    add(store, a, *[(f"2026-{m:02d}-{d:02d}", "ACME PAYROLL", 200000) for m in (10, 11, 12) for d in (5, 20)],
        *[(f"2026-{m:02d}-02", "RENT", -90000) for m in (10, 11, 12)], *[(f"2026-{m:02d}-08", "NETFLIX", -1799) for m in (10, 11, 12)])
    balance(store, a, ("2026-12-29", 300000))
    balance(store, c, ("2026-12-29", -25000))
    goal(store, saved=40000, aid=a)
    s = insights.safe_to_spend(store, TODAY)
    # Rent on Jan 2 comes before payday on Jan 5. Netflix on Jan 8 doesn't.
    assert (s["cash"], s["owed"], s["aside"], s["due"], s["payday"]) == (300000, 25000, 40000, 90000, "2027-01-05")
    assert s["amount"] == 145000 and s["days"] == 7 and s["daily"] == 145000 // 7
    with store.db as db:
        db.execute("INSERT INTO ignored VALUES('rent','Rent')")
    assert insights.safe_to_spend(store, TODAY)["due"] == 0


def test_without_a_paycheck_it_looks_30_days_ahead(store):
    a = account(store)
    add(store, a, *[(f"2026-{m:02d}-15", "NETFLIX", -1799) for m in (10, 11, 12)])
    balance(store, a, ("2026-12-29", 1000))
    s = insights.safe_to_spend(store, TODAY)
    assert s["payday"] is None and s["until"] == "2027-01-28" and s["amount"] == 1000 - 1799 and s["daily"] == 0


def test_investments_in_a_debit_account_are_not_cash(store):
    a = account(store, source="snaptrade", name="Cash Management")
    balance(store, a, ("2026-12-29", 100000))
    with store.db as db:
        db.execute("INSERT INTO holdings VALUES(?,'XYZ','Fund','etf','1','300',1,30000,'USD',0)", (a,))
        db.execute("INSERT INTO holdings VALUES(?,'SPAXX','Core','mutualfund','700','1',1,70000,'USD',1)", (a,))
    assert insights.safe_to_spend(store, TODAY)["cash"] == 70000
    with store.db as db:
        db.execute("UPDATE holdings SET value=NULL WHERE symbol='XYZ'")
    assert insights.safe_to_spend(store, TODAY) is None  # not guessed


def test_goals_cannot_set_aside_more_than_an_account_has(store):
    a, b = account(store), account(store, name="Second")
    balance(store, a, ("2026-12-29", 10000))
    balance(store, b, ("2026-12-29", 50000))
    goal(store, saved=90000, aid=a)
    s = insights.safe_to_spend(store, TODAY)
    assert s["aside"] == 10000 and s["amount"] == 50000 and s["over"] == ["Checking"]


def test_nothing_to_say_without_a_balance(store):
    account(store)
    assert insights.safe_to_spend(store, TODAY) is None


# ---- goals

def test_goal_dates(store):
    goal(store, target=100000, saved=40000, monthly=25000, by="2027-04-01")
    g = insights.goals(store, TODAY)[0]
    assert g["left"] == 60000 and g["reach"] == "2027-03" and g["needed"] == 15000 and not g["late"]
    goal(store, target=100, saved=500, monthly=1)
    goal(store, target=100, saved=0, by="2026-01-01")
    done, late = insights.goals(store, TODAY)[1:]
    assert done["left"] == 0 and done["reach"] is None and late["late"] and late["needed"] is None


def test_goal_rules(client):
    a = client.post("/api/accounts", json={"name": "Savings", "kind": "bank", "balance": "900"}).json["id"]
    loan = client.post("/api/accounts", json={"name": "Loan", "kind": "loan", "balance": "900"}).json["id"]
    post = lambda **k: client.post("/api/goals", json={"name": "Trip", "target": "5,000", **k})
    gid = post(account_id=a, whole=True).json["id"]
    assert client.get("/api/overview").json["goals"][0]["saved"] == 90000
    assert "already counts" in post(account_id=a, saved="10").json["error"]
    assert client.put(f"/api/goals/{gid}", json={"name": "Trip", "target": 5000, "account_id": a, "saved": 100, "monthly": 50}).status_code == 204
    assert post(account_id=a, saved="10").status_code == 201
    for bad in ({"target": "0"}, {"target": "x"}, {"saved": "-1"}, {"saved": "x"}, {"by": "soon"}, {"account_id": loan}, {"whole": True}, {"monthly": "x"}, {"account_id": [1]}):
        assert post(**bad).status_code == 400, bad
    client.delete(f"/api/accounts/{a}")
    assert client.get("/api/overview").json["goals"][0]["account"] is None  # the goal outlives the account
    assert client.delete(f"/api/goals/{gid}").status_code == 204 and len(client.get("/api/overview").json["goals"]) == 1


# ---- monthly summary

def test_a_running_month_is_compared_with_the_same_days(store):
    a = account(store)
    add(store, a, ("2026-10-20", "VONS", -100), ("2026-11-05", "VONS", -10000), ("2026-11-25", "VONS", -99999), ("2026-11-03", "ACME PAYROLL", 50000),
        ("2026-12-04", "VONS", -14000), ("2026-12-05", "ACME PAYROLL", 50000), ("2026-12-06", "IKEA", -9000), ("2026-12-07", "TO SAVINGS TRANSFER", -7000))
    s = insights.summary(store, "2026-12", date(2026, 12, 10))
    assert (s["in"], s["out"], s["left"], s["rate"]) == (50000, 23000, 27000, 0.54)
    assert s["before"] == {"month": "2026-11", "through": "2026-11-10", "in": 50000, "out": 10000, "left": 40000}
    assert s["changes"] == [{"category": "Home", "now": 9000, "before": 0}, {"category": "Groceries", "now": 14000, "before": 10000}]
    assert [b["amount"] for b in s["big"]] == [-14000, -9000]
    assert insights.summary(store, "2026-11", date(2026, 12, 10))["before"] is None  # October's records start partway
    whole = insights.summary(store, "2026-12", date(2027, 1, 10))["before"]
    assert whole["through"] is None and whole["out"] == 109999


# ---- S&P 500 comparison

def prices(store, *pairs):
    with store.db as db:
        db.executemany("REPLACE INTO closes VALUES(?,?)", pairs)


def moved(store, aid, day, type_, amount, text="x", symbol=""):
    with store.db as db:
        n = db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        db.execute("INSERT INTO transactions(account_id,key,day,description,amount,type,symbol) VALUES(?,?,?,?,?,?,?)", (aid, f"m{n}", day, text, amount, type_, symbol))


@pytest.fixture
def broker(store):
    prices(store, ("2026-12-01", 100.0), ("2026-12-08", 110.0), ("2026-12-15", 99.0))
    return account(store, "investment", "snaptrade", "Brokerage")


def test_deposits_are_not_gains(store, broker):
    balance(store, broker, ("2026-12-01", 100000), ("2026-12-08", 220000), ("2026-12-15", 231000))
    moved(store, broker, "2026-12-08", "CONTRIBUTION", 100000)
    moved(store, broker, "2026-12-08", "BUY", -100000)
    moved(store, broker, "2026-12-09", "DIVIDEND", 500)
    p = insights.performance(store, TODAY, None)
    assert p["you"] == pytest.approx(1.1 * 1.05 - 1) and p["index"] == pytest.approx(-0.01)
    assert p["points"][-1] == {"day": "2026-12-15", "you": 1550, "index": -100} and not p["skipped"] and not p["unsure"]


@pytest.mark.parametrize("amount,type_", [(50000, "CONTRIBUTION"), (-50000, "WITHDRAWAL")])
def test_a_deposit_that_shows_up_a_day_late_cancels_out(store, broker, amount, type_):
    balance(store, broker, ("2026-12-01", 100000), ("2026-12-08", 100000), ("2026-12-09", 100000 + amount), ("2026-12-15", 100000 + amount))
    moved(store, broker, "2026-12-08", type_, amount)
    assert insights.performance(store, TODAY, None)["you"] == pytest.approx(0)


def test_adding_an_account_is_not_a_gain(store, broker):
    b = account(store, "investment", "snaptrade", "Roth")
    balance(store, broker, ("2026-12-01", 100000), ("2026-12-08", 100000), ("2026-12-15", 100000))
    balance(store, b, ("2026-12-08", 900000), ("2026-12-15", 1000000))
    assert insights.performance(store, TODAY, None)["you"] == pytest.approx(0.1)


def test_moving_between_my_accounts_is_neither(store, broker):
    b = account(store, "investment", "snaptrade", "Roth")
    balance(store, broker, ("2026-12-01", 100000), ("2026-12-15", 40000))
    balance(store, b, ("2026-12-01", 100000), ("2026-12-15", 160000))
    moved(store, broker, "2026-12-10", "TRANSFER", -60000)
    moved(store, b, "2026-12-10", "TRANSFER", 60000)
    assert insights.performance(store, TODAY, None)["you"] == pytest.approx(0)


def test_shares_moved_without_a_value_leave_both_lines_out(store, broker):
    prices(store, ("2026-12-09", 200.0), ("2026-12-10", 400.0), ("2026-12-16", 440.0))
    balance(store, broker, ("2026-12-08", 100000), ("2026-12-09", 100000), ("2026-12-10", 900000), ("2026-12-16", 990000))
    moved(store, broker, "2026-12-09", "EXTERNAL_ASSET_TRANSFER_IN", 0, symbol="AAPL")
    p = insights.performance(store, TODAY, None)
    assert p["skipped"] == 2 and p["you"] == pytest.approx(0.1) and p["index"] == pytest.approx(0.1)


def test_unknown_types_are_reported(store, broker):
    balance(store, broker, ("2026-12-01", 100000), ("2026-12-15", 100000))
    moved(store, broker, "2026-12-08", "JOURNALED", 5)
    moved(store, broker, "2026-12-08", "", 5, "PURCHASE INTO CORE ACCOUNT")
    assert insights.performance(store, TODAY, None)["unsure"] == 1


def test_comparison_waits_for_a_week_and_stops_at_the_last_price(store, broker):
    balance(store, broker, ("2026-12-10", 100000), ("2026-12-15", 100000), ("2026-12-29", 500000))
    p = insights.performance(store, TODAY, None)
    assert not p["ready"] and p["ready_on"] == "2026-12-17"
    prices(store, ("2026-12-28", 99.0))
    assert not insights.performance(store, TODAY, None)["ready"]
    prices(store, ("2026-12-29", 99.0))
    assert insights.performance(store, TODAY, None)["through"] == "2026-12-29"


def test_hand_entered_investments_are_left_out(store, broker):
    m = account(store, "investment", "manual", "Gold")
    balance(store, m, ("2026-12-01", 1), ("2026-12-15", 9))
    balance(store, broker, ("2026-12-01", 100), ("2026-12-15", 100))
    p = insights.performance(store, TODAY, None)
    assert p["you"] == 0 and p["left_out"] == ["Gold"]


def test_prices_are_fetched_politely_and_survive_a_failure(store):
    calls, now = [], datetime(2026, 12, 29, tzinfo=timezone.utc)

    def opener(url, timeout):
        calls.append(url)
        if len(calls) == 2:
            raise TimeoutError
        return BytesIO(b"observation_date,SP500\n2026-11-30,7000.5\n2026-12-25,\n2026-12-28,7418.97\n")
    market.update(store, opener, now)
    assert not calls  # nothing to compare yet
    a = account(store, "investment", "snaptrade", "B")
    balance(store, a, ("2026-12-01", 5))
    market.update(store, opener, now)
    market.update(store, opener, now + timedelta(hours=6))
    assert len(calls) == 1 and calls[0].endswith("cosd=2026-11-21")
    want = [{"day": "2026-11-30", "close": 7000.5}, {"day": "2026-12-28", "close": 7418.97}]
    assert store.all("SELECT * FROM closes ORDER BY day") == want
    market.update(store, opener, now + timedelta(hours=12))
    assert store.all("SELECT * FROM closes ORDER BY day") == want
    market.update(store, opener, now + timedelta(hours=24))
    assert calls[-1].endswith("cosd=2026-12-18")
    assert market.read("<html>sorry</html>") == []


def test_ignoring_a_payment_and_putting_it_back(client):
    assert client.put("/api/ignored", json={"payee": "vons", "name": "Vons"}).status_code == 204
    assert client.get("/api/spending").json["ignored"] == [{"payee": "vons", "name": "Vons"}]
    assert client.delete("/api/ignored?payee=vons").status_code == 204 and client.get("/api/spending").json["ignored"] == []


def test_an_older_database_gains_the_new_tables(tmp_path):
    s = Store(tmp_path / "old.sqlite3")
    account(s)
    for t in ("goals", "ignored", "closes"):
        s.db.execute(f"DROP TABLE {t}")
    s.close()
    s = Store(tmp_path / "old.sqlite3")
    assert insights.goals(s, TODAY) == [] and s.one("SELECT COUNT(*) n FROM accounts")["n"] == 1
    s.close()


def test_demo_shows_every_feature(tmp_path):
    build(tmp_path / "d.sqlite3", TODAY)
    c = create_app(tmp_path / "d.sqlite3", demo=True, today=lambda: TODAY).test_client()
    o, s, i = (c.get(f"/api/{p}").json for p in ("overview", "spending", "investments"))
    assert o["safe"]["payday"] and len(o["goals"]) == 2 and s["summary"]["before"] and i["versus"]["ready"] and not i["versus"]["unsure"]
    assert {r["name"] for r in s["recurring"] if r["subscription"]} >= {"Netflix.com", "Spotify Usa"}


# ---- the Summary page

def invested(store, name="Roth IRA", kind="investment"):
    return account(store, kind, "snaptrade", name)


def test_market_change_skips_repeated_balances(store):
    a = invested(store)
    balance(store, a, ("2026-12-26", 90000), ("2026-12-27", 100000), ("2026-12-28", 99000), ("2026-12-29", 99000))
    assert insights.changes(store, TODAY) == {a: {"amount": -1000, "part": -0.01, "since": "2026-12-27"}}


def test_market_change_is_unknown_when_money_moved(store):
    a, b = invested(store), invested(store, "Individual")
    for i in (a, b):
        balance(store, i, ("2026-12-28", 100000), ("2026-12-29", 130000))
    moved(store, a, "2026-12-27", "CONTRIBUTION", 30000)  # the balance caught up late
    moved(store, b, "2026-12-29", "DIVIDEND", 100)
    assert set(insights.changes(store, TODAY)) == {b}


def test_ira_deposits_by_year(store):
    a, b = invested(store), invested(store, "Individual")
    for i in (a, b):
        moved(store, i, "2026-03-01", "CONTRIBUTION", 20000)
    moved(store, a, "2026-04-01", "DIVIDEND", 500)
    moved(store, a, "2025-04-01", "CONTRIBUTION", 100)
    assert insights.ira(store, TODAY) == [{"year": 2026, "limit": 750000, "amount": 20000}, {"year": 2025, "limit": None, "amount": 100}]


def test_early_in_a_month_the_last_one_shows(store):
    a = account(store)
    add(store, a, ("2026-12-20", "VONS", -5000), ("2026-12-21", "REDEMPTION FROM CORE ACCOUNT", 5000))
    s = reports.spent(store, date(2027, 1, 1))
    assert (s["month"], s["running"], s["total"]) == ("2026-12", False, 5000)
    assert [r["description"] for r in reports.recent(store, 6)] == ["VONS"]


def test_one_account_page(tmp_path):
    build(tmp_path / "d.sqlite3", TODAY)
    c = create_app(tmp_path / "d.sqlite3", demo=True, today=lambda: TODAY).test_client()
    rows = {a["name"]: a for a in c.get("/api/accounts").json["accounts"]}
    d = c.get(f"/api/accounts/{rows['Roth IRA']['id']}?range=3m").json
    assert d["account"]["balance"] == rows["Roth IRA"]["balance"] == d["history"]["points"][-1]["amount"]
    assert d["holdings"] and {r["account"] for r in d["recent"]} == {"Roth IRA"}
    assert c.get("/api/accounts/999").status_code == 400
    assert c.get("/api/goals").json["places"] and c.get("/api/overview").json["spent"]["categories"]
