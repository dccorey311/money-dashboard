"""The decision journal: why you would or wouldn't buy a stock, and what its price did afterwards. It stays in this app."""
from __future__ import annotations

from datetime import date

from .store import MoneyError, Store

CALLS = {"would_buy": "Would buy", "bought": "Bought", "skipped": "Skipped"}
LONGEST = 1000


def add(store: Store, ticker: str, call, why, change, price: float | None, today: date) -> None:
    why, change = (str(x or "").strip() for x in (why, change))
    if call not in CALLS:
        raise MoneyError("Choose Would buy, Bought or Skipped.")
    if not why or not change:
        raise MoneyError("Say why, and what would change your mind.")
    if max(len(why), len(change)) > LONGEST:
        raise MoneyError(f"Keep each answer under {LONGEST:,} characters.")
    if not price:
        raise MoneyError(f"There's no price for {ticker.replace('-', '.')} yet, so it couldn't be tracked. Check the stock, then save.")
    with store.db as db:
        db.execute("INSERT INTO journal(ticker, day, call, why, change_mind, price) VALUES(?,?,?,?,?,?)",
                   (ticker, today.isoformat(), call, why, change, price))


def remove(store: Store, entry: int) -> None:
    with store.db as db:
        db.execute("DELETE FROM journal WHERE id=?", (entry,))


def entries(store: Store, prices: dict[str, float | None]) -> list[dict]:
    """Newest first, each with the price move since and the S&P 500's over the same days, when both ends are known."""
    latest = store.one("SELECT day, close FROM closes ORDER BY day DESC LIMIT 1")
    out = []
    for e in store.all("SELECT * FROM journal ORDER BY id DESC"):
        start = store.one("SELECT day, close FROM closes WHERE day<=? ORDER BY day DESC LIMIT 1", e["day"])
        now = prices.get(e["ticker"])
        out.append({**e, "call": CALLS[e["call"]], "now": now,
                    "move": now / e["price"] - 1 if now and e["price"] else None,
                    "market": latest["close"] / start["close"] - 1 if start and latest["day"] > start["day"] else None})
    return out
