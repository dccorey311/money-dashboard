"""The Research page: the value bot, Seeking Alpha headlines and what is allowed to leave the app. Nothing here uses the network."""
import json
import urllib.error
from datetime import date
from io import BytesIO

import pytest

from moneydash import journal, research
from moneydash.demo import build, fake_desk
from moneydash.store import MoneyError, Store
from moneydash.web import create_app

TODAY = date(2026, 12, 29)
ITEM = ("<item><title>{t}</title><link>{link}</link><guid>{t}</guid><pubDate>Mon, 21 Dec 2026 03:36:02 -0500</pubDate>"
        "<sa:author_name>Jane</sa:author_name></item>")


def feed(*items):
    return f'<?xml version="1.0"?><rss xmlns:sa="https://seekingalpha.com/api/1.0"><channel>{"".join(items)}</channel></rss>'.encode()


def item(title, link="https://seekingalpha.com/symbol/KO/news?source=feed"):
    return ITEM.format(t=title, link=link)


class Web:
    """Answers requests and remembers them."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def __call__(self, request, timeout):
        self.asked.append(request)
        a = self.answer(request) if callable(self.answer) else self.answer
        if isinstance(a, int):
            raise urllib.error.HTTPError(request.full_url, a, "", {}, BytesIO(b"<html>"))
        if isinstance(a, Exception):
            raise a
        r = BytesIO(a if isinstance(a, bytes) else json.dumps(a).encode())
        r.headers = {"ETag": '"one"'}
        return r


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


def stock(t, **more):
    return {"ticker": t, "symbol": t.replace("-", "."), "name": t, **more}


def test_holdings_are_sorted_into_companies_and_the_rest():
    h = lambda s, kind, value=100: {"symbol": s, "name": s + " name", "kind": kind, "value": value, "share": 0.1}
    stocks, others = research.split([h("BRK.B", "stock"), h("KO", "stock"), h("BRK/B", "stock", 50), h("VTI", "etf"), h("BTC", "crypto"), h("912828ZT0", "stock")])
    assert [(s["ticker"], s["value"]) for s in stocks] == [("BRK-B", 150), ("KO", 100)]
    assert [(o["symbol"], o["kind"]) for o in others] == [("VTI", "ETF"), ("BTC", "Crypto"), ("912828ZT0", "Other")]


def test_headlines_only_link_to_seeking_alpha():
    bad = ["http://seekingalpha.com/a", "https://seekingalpha.com.evil.test/a", "https://evil.test/", "javascript:alert(1)", "https://x@evil.test/seekingalpha.com", "https://[bad"]
    got = research.read_feed(feed(item("Good"), *(item(f"Bad {n}", u) for n, u in enumerate(bad)), "<item><title>No date</title></item>"), "KO")
    assert [i["title"] for i in got] == ["Good"] and got[0]["author"] == "Jane"


def test_feeds_that_could_exhaust_memory_are_refused():
    with pytest.raises(ValueError):
        research.read_feed(b'<!DOCTYPE x [<!ENTITY a "b">]><rss>&a;</rss>', "KO")


def test_feeds_are_asked_for_once_an_hour_and_shared_stories_appear_once():
    web, clock = Web(lambda r: 304 if r.get_header("If-none-match") else feed(item("Same story"))), Clock()
    desk = research.Desk("", web, clock)
    both = [stock("KO"), stock("BRK-B")]
    first = desk.headlines(both)
    assert [i["symbols"] for i in first["items"]] == [["KO", "BRK.B"]] and not first["missing"]
    assert web.asked[1].full_url.endswith("/BRK.B.xml")
    desk.headlines(both)
    assert len(web.asked) == 2
    clock.now += research.HOUR
    assert desk.headlines(both) == first and len(web.asked) == 4  # unchanged feeds keep their headlines


def test_seeking_alpha_is_left_alone_after_it_refuses():
    web, clock = Web(403), Clock()
    desk = research.Desk("", web, clock)
    assert desk.headlines([stock("KO"), stock("PEP")]) == {"items": [], "missing": ["KO", "PEP"], "skipped": 0}
    clock.now += research.HOUR * 2
    desk.headlines([stock("KO")])
    assert len(web.asked) == 1
    clock.now += research.PAUSE
    desk.headlines([stock("KO")])
    assert len(web.asked) == 2


@pytest.mark.parametrize("answer", [500, OSError("down"), b"<rss", b"<!DOCTYPE x>"])
def test_a_broken_feed_keeps_the_old_headlines(answer):
    web, clock = Web(feed(item("Old"))), Clock()
    desk = research.Desk("", web, clock)
    desk.headlines([stock("KO")])
    web.answer, clock.now = answer, clock.now + research.HOUR
    assert [i["title"] for i in desk.headlines([stock("KO")])["items"]] == ["Old"]


def test_only_the_ticker_is_sent_to_seeking_alpha():
    web = Web(feed())
    research.Desk("", web, Clock()).headlines([stock("KO", value=123456, share=0.5)])
    r = web.asked[0]
    assert r.full_url == "https://seekingalpha.com/api/sa/combined/KO.xml" and r.data is None and dict(r.headers) == {"User-agent": research.AGENT}


@pytest.mark.parametrize("url,answer,words", [
    ("", {}, "isn't connected"), ("192.168.1.10:8090", {}, "should look like"), ("http://bot", OSError(), "Can't reach"),
    ("http://bot", 404, "may need an update"), ("http://bot", b"<html>", "couldn't be read"), ("http://bot", b"[]", "couldn't be read")])
def test_value_bot_problems_are_explained(url, answer, words):
    with pytest.raises(MoneyError, match=words):
        research.Desk(url, Web(answer)).bot("GET", "/api/watchlist")


# ---- the pages

@pytest.fixture
def make(tmp_path):
    path = tmp_path / "d.sqlite3"
    build(path, TODAY)
    return lambda desk: create_app(path, demo=True, today=lambda: TODAY, desk=desk).test_client()


def test_research_page(make):
    c = make(fake_desk())
    d = c.get("/api/research").json
    by = {s["ticker"]: s for s in d["stocks"]}
    assert set(by) == {"AAPL", "ELF", "CELH"} and by["CELH"]["bot"] is None and by["AAPL"]["bot"]["result"]["verdict"] == "Overpriced"
    assert {o["symbol"] for o in d["others"]} == {"FXAIX", "VTI", "SCHD"}
    assert c.post("/api/research/check", json={"tickers": ["CELH", "AAPL", "TSLA"]}).json == {"added": 1, "failed": {}}
    assert c.get("/api/research").json["stocks"][2]["bot"]
    assert c.get("/api/research/news").json["items"] and c.get("/api/research/news?ticker=ELF").json["items"]
    assert c.get("/api/research/brief/AAPL").json["brief"]["points"]
    assert c.post("/api/research/brief/ELF", json={}).json["brief"]


def test_only_stocks_you_hold_can_be_looked_up(make):
    web = Web({"items": []})
    c = make(research.Desk("http://bot", web))
    for path in ("news?ticker=TSLA", "brief/TSLA", "brief/VTI"):
        assert c.get(f"/api/research/{path}").status_code == 404
    assert c.post("/api/research/brief/TSLA", json={}).status_code == 404
    assert {(r.method, r.full_url) for r in web.asked} == {("GET", "http://bot/api/watchlist")}


def test_page_still_works_without_the_value_bot(make):
    d = make(research.Desk("")).get("/api/research").json
    assert d["stocks"] and not d["connected"] and d["problem"] is None
    d = make(research.Desk("http://bot", Web(OSError()))).get("/api/research").json
    assert d["stocks"] and d["connected"] and "Can't reach" in d["problem"]


def test_research_needs_a_sign_in(tmp_path):
    web = Web({"items": []})
    c = create_app(tmp_path / "t.sqlite3", background=False, desk=research.Desk("http://bot", web)).test_client()
    for path in ("research", "research/news", "research/brief/KO"):
        assert c.get(f"/api/{path}").status_code == 401
    assert c.post("/api/research/check", json={"tickers": ["KO"]}).status_code == 401 and not web.asked


def test_watchlist_add_look_up_and_remove(make):
    c = make(fake_desk())
    assert c.get("/api/research").json["watching"] == []
    assert c.post("/api/research/watch", json={"ticker": " brk.b "}).status_code == 200
    [w] = c.get("/api/research").json["watching"]
    assert w["ticker"] == "BRK-B" and w["symbol"] == "BRK.B" and w["bot"]["growth"]["tests"]["Sales growth"]["points"] == 1
    assert c.get("/api/research/news?ticker=BRK-B").status_code == 200
    assert c.delete("/api/research/watch/BRK-B").status_code == 200
    assert c.get("/api/research").json["watching"] == [] and c.get("/api/research/news?ticker=BRK-B").status_code == 404


def test_a_bad_ticker_is_never_sent_to_the_value_bot(make):
    web = Web({"items": []})
    c = make(research.Desk("http://bot", web))
    assert c.post("/api/research/watch", json={"ticker": "../recheck"}).status_code == 400
    assert c.delete("/api/research/watch/a%3Fb").status_code == 400 and not web.asked


def test_journal_keeps_the_price_and_compares_it(make):
    c = make(fake_desk())
    entry = {"ticker": "AAPL", "call": "skipped", "why": "Too expensive", "change": "Under $200"}
    assert c.post("/api/research/journal", json=entry).status_code == 200
    [j] = c.get("/api/research").json["journal"]
    assert (j["call"], j["why"], j["price"], j["day"], j["move"]) == ("Skipped", "Too expensive", 262.3, TODAY.isoformat(), 0)
    for bad in ({**entry, "call": "sell"}, {**entry, "why": " "}, {**entry, "change": "x" * 1001}):
        assert c.post("/api/research/journal", json=bad).status_code == 400
    assert c.post("/api/research/journal", json={**entry, "ticker": "TSLA"}).status_code == 404
    assert c.delete(f"/api/research/journal/{j['id']}").status_code == 200 and c.get("/api/research").json["journal"] == []


def test_journal_compares_with_the_market_over_the_same_days(tmp_path):
    store = Store(tmp_path / "j.sqlite3")
    journal.add(store, "KO", "bought", "why", "change", 50.0, date(2026, 12, 20))  # a Sunday
    with store.db as db:
        db.executemany("INSERT INTO closes VALUES(?,?)", [("2026-12-18", 100.0), ("2026-12-28", 110.0)])
    [e] = journal.entries(store, {"KO": 60.0})
    assert e["move"] == pytest.approx(0.2) and e["market"] == pytest.approx(0.1)
    [e] = journal.entries(store, {})
    assert e["move"] is None and e["now"] is None


def test_journal_needs_a_price_to_track(make):
    c = make(fake_desk())
    entry = {"ticker": "CELH", "call": "would_buy", "why": "Growing", "change": "Stops growing"}
    r = c.post("/api/research/journal", json=entry)
    assert r.status_code == 400 and "no price" in r.json["error"] and c.get("/api/research").json["journal"] == []


def test_value_bot_trouble_is_explained_for_a_watched_stock(make):
    r = make(research.Desk("http://bot", Web(OSError()))).get("/api/research/brief/TSLA")
    assert r.status_code == 400 and "Can't reach" in r.json["error"]


def test_the_value_bots_growth_warning_is_passed_on():
    item = {"ticker": "KO", "growth": {"growth_1y": 1.3, "caution": "Check this.", "tests": [["Sales growth", 2, "130% in 2026"]]}}
    got = research.Desk("http://bot", Web({"items": [item]})).checked()["KO"]["growth"]
    assert got["caution"] == "Check this." and got["tests"]["Sales growth"]["points"] == 2


def test_balances_are_not_sent_to_the_value_bot(make):
    web = Web({"items": []})
    make(research.Desk("http://bot", web)).post("/api/research/check", json={"tickers": ["AAPL"]})
    assert [(r.method, r.full_url, r.data) for r in web.asked] == [
        ("GET", "http://bot/api/watchlist", None), ("POST", "http://bot/api/watchlist", b'{"ticker": "AAPL"}')]
