"""The Research page: what your value bot says about the stocks you hold or watch, and Seeking Alpha headlines.

Only ticker symbols leave this app: to your own value bot when you ask it to check a stock, and to Seeking Alpha
for its public feeds. Balances never do. Headlines are kept in memory for an hour, always link back to Seeking Alpha,
and are never saved or given to Claude.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from xml.etree import ElementTree

from .store import MoneyError

log = logging.getLogger(__name__)
FEED = "https://seekingalpha.com/api/sa/combined/{}.xml"
AGENT = "PersonalFeedReader/1.0"
SA = "{https://seekingalpha.com/api/1.0}"
HOUR = 3600
PAUSE = 6 * HOUR  # how long to leave Seeking Alpha alone after it says no
PATIENCE = 15     # seconds one page view may spend fetching feeds; the next view carries on
MOST = 25         # stocks with headlines, largest first
TICKER = re.compile(r"[A-Z][A-Z0-9]{0,5}(-[A-Z]{1,2})?")
RESULT = ("name", "verdict", "reason", "price", "price_date", "low", "mid", "high", "quality", "quality_passed", "confidence")
FIGURES = ("growth_1y", "margin", "cash_margin", "share_growth")
NOT_COMPANIES = {"etf": "ETF", "mutualfund": "Mutual fund", "crypto": "Crypto", "option": "Option", "bond": "Bond", "future": "Future"}


def ticker(symbol: str) -> str | None:
    """The value bot's spelling: BRK.B and BRK/B are BRK-B. None when it isn't a US-style ticker."""
    t = re.sub(r"[./ ]", "-", symbol.strip().upper())
    return t if TICKER.fullmatch(t) else None


def split(holdings: list[dict]) -> tuple[list[dict], list[dict]]:
    """Companies that can be looked up, largest first, and everything else."""
    stocks, others = {}, {}
    for h in holdings:
        t = ticker(h["symbol"]) if h["kind"] in ("stock", "adr") else None
        if t is None:
            others.setdefault(h["symbol"] or h["name"], {"symbol": h["symbol"], "name": h["name"], "kind": NOT_COMPANIES.get(h["kind"], "Other")})
            continue
        s = stocks.setdefault(t, {"ticker": t, "symbol": h["symbol"], "name": h["name"], "value": 0, "share": 0})
        s["value"] = None if s["value"] is None or h["value"] is None else s["value"] + h["value"]
        s["share"] = None if s["share"] is None or h["share"] is None else s["share"] + h["share"]
    return list(stocks.values()), list(others.values())


def read_feed(raw: bytes, symbol: str) -> list[dict]:
    """Headlines from one feed. The text comes from outside, so links may only go to Seeking Alpha."""
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:  # feeds don't need these, and they can be used to exhaust memory
        raise ValueError("unexpected XML")
    out = []
    for item in ElementTree.fromstring(raw).iter("item"):
        text = lambda tag: " ".join((item.findtext(tag) or "").split())[:300]
        title, link = text("title"), text("link")
        try:
            where, at = urlsplit(link), parsedate_to_datetime(text("pubDate"))
        except (TypeError, ValueError):
            continue
        if not title or where.scheme != "https" or where.netloc not in ("seekingalpha.com", "www.seekingalpha.com"):
            continue
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)  # "-0000" means UTC
        out.append({"id": text("guid") or link, "title": title, "link": link, "author": text(SA + "author_name"), "at": at.timestamp(), "symbols": [symbol]})
    return out


class Desk:
    def __init__(self, url: str | None = None, opener=urllib.request.urlopen, clock=time.time):
        self.url = (os.environ.get("VALUEBOT_URL", "") if url is None else url).strip().rstrip("/")
        self.opener, self.clock = opener, clock
        self.feeds: dict[str, dict] = {}
        self.lock, self.quiet_until = threading.Lock(), 0.0

    # ---- the value bot

    def bot(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self.url:
            raise MoneyError("The value bot isn't connected.")
        if not self.url.startswith(("http://", "https://")):
            raise MoneyError("VALUEBOT_URL should look like http://192.168.1.10:8090.")
        data = None if body is None else json.dumps(body).encode()
        try:
            request = urllib.request.Request(self.url + path, data, {"Content-Type": "application/json"}, method=method)
            with self.opener(request, timeout=10) as r:
                raw = r.read(5_000_000)
        except urllib.error.HTTPError as e:
            raise MoneyError(_reason(e)) from None
        except (OSError, ValueError, http.client.HTTPException):
            raise MoneyError("Can't reach the value bot. Check that its container is running.") from None
        try:
            answer = json.loads(raw or b"{}")
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise MoneyError("The value bot's answer couldn't be read. It may need an update.")
        return answer

    def checked(self) -> dict[str, dict]:
        """What the value bot has for each company on its watchlist."""
        out = {}
        for i in self.bot("GET", "/api/watchlist").get("items") or []:
            r, g = i.get("result"), i.get("growth") or {}
            out[i["ticker"]] = {"checking": bool(i.get("checking")) and not r, "error": i.get("error"), "checked": i.get("checked"),
                                "result": {k: r.get(k) for k in RESULT} if r else None,
                                "growth": {**{k: g.get(k) for k in FIGURES}, "caution": g.get("caution") or "",
                                           "tests": {n: {"points": p, "text": t} for n, p, t in g.get("tests") or []}} if g else None}
        return out

    # ---- Seeking Alpha

    def headlines(self, stocks: list[dict]) -> dict:
        wanted = stocks[:MOST]
        with self.lock:  # two open pages mustn't fetch the same feeds twice
            stop = self.clock() + PATIENCE
            for s in wanted:
                old, now = self.feeds.get(s["ticker"]), self.clock()
                if now < self.quiet_until or now >= stop:
                    break
                if not old or now - old["tried"] >= HOUR:
                    self._fetch(s, old or {"items": [], "etag": None, "ok": False}, now)
            feeds = {s["ticker"]: self.feeds.get(s["ticker"]) for s in wanted}
        merged: dict[str, dict] = {}
        for f in feeds.values():
            for i in f["items"] if f else []:
                seen = merged.setdefault(i["id"], {**i, "symbols": []})
                seen["symbols"] = seen["symbols"] + i["symbols"]
        return {"items": sorted(merged.values(), key=lambda i: -i["at"])[:40],
                "missing": [s["symbol"] for s in wanted if not (feeds[s["ticker"]] or {}).get("ok")], "skipped": len(stocks) - len(wanted)}

    def _fetch(self, stock: dict, old: dict, now: float) -> None:
        symbol = stock["ticker"].replace("-", ".")
        request = urllib.request.Request(FEED.format(symbol), headers={"User-Agent": AGENT, **({"If-None-Match": old["etag"]} if old["etag"] else {})})
        new = {**old, "tried": now}
        try:
            with self.opener(request, timeout=8) as r:
                new.update(items=read_feed(r.read(2_000_000), stock["symbol"]), etag=r.headers.get("ETag"), ok=True)
        except urllib.error.HTTPError as e:
            if e.code != 304:
                new["ok"] = bool(old["items"])
                log.warning("Seeking Alpha answered with error %s", e.code)
            if e.code in (401, 403, 429):  # it wants to be left alone, so it is
                self.quiet_until = now + PAUSE
        except (OSError, ValueError, http.client.HTTPException, ElementTree.ParseError) as e:
            new["ok"] = bool(old["items"])
            log.warning("Seeking Alpha headlines failed: %s", type(e).__name__)
        self.feeds[stock["ticker"]] = new


def _reason(e: urllib.error.HTTPError) -> str:
    try:
        return str(json.loads(e.read(10_000))["error"])[:300]
    except (OSError, ValueError, KeyError, TypeError):
        return "The value bot doesn't know that request. It may need an update." if e.code == 404 else f"The value bot answered with error {e.code}."
