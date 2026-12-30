"""Daily S&P 500 closes from FRED, the St. Louis Fed's public data site. Nothing about you is sent: only the series and a start date."""
from __future__ import annotations

import csv
import logging
import urllib.request
from datetime import date, datetime, timedelta, timezone

from .store import Store

log = logging.getLogger(__name__)
URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500&cosd="
WAIT = timedelta(hours=11)


def read(text: str) -> list[tuple[str, float]]:
    out = []
    for row in list(csv.reader(text.splitlines()))[1:]:
        try:
            day, close = date.fromisoformat(row[0]).isoformat(), float(row[1])
        except (ValueError, IndexError):  # holidays are listed with no value
            continue
        if 0 < close < 1e9:
            out.append((day, close))
    return out


def update(store: Store, opener=urllib.request.urlopen, now: datetime | None = None) -> None:
    """Fetches closes since your first investment balance. A failure keeps the ones already here."""
    now = now or datetime.now(timezone.utc)
    first = store.one("SELECT MIN(b.day) d FROM balances b JOIN accounts a ON a.id=b.account_id WHERE a.kind='investment'")["d"]
    tried = store.get("market_tried")
    if not first or (tried and now - datetime.fromisoformat(tried) < WAIT):
        return
    store.put("market_tried", now.isoformat())
    have = store.one("SELECT MIN(day) a, MAX(day) b FROM closes")
    start = date.fromisoformat(first) - timedelta(days=10)
    if have["a"] and have["a"] <= first:
        start = max(start, date.fromisoformat(have["b"]) - timedelta(days=10))
    try:
        # FRED leaves requests with names it doesn't know hanging, so this uses Python's own standard one.
        with opener(URL + start.isoformat(), timeout=30) as r:
            rows = read(r.read(2_000_000).decode("utf-8", "replace"))
    except OSError as e:
        log.warning("Couldn't fetch S&P 500 prices: %s", type(e).__name__)
        return
    if not rows:
        log.warning("The S&P 500 price file couldn't be read.")
    with store.db as db:
        db.executemany("REPLACE INTO closes VALUES(?,?)", rows)
