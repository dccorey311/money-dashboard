"""One password for the whole app, chosen on first use with a setup code from the container's log."""
from __future__ import annotations

import hmac
import secrets
import time

from werkzeug.security import check_password_hash, generate_password_hash

from .store import MoneyError, Store

SHORTEST = 10


def secret_key(store: Store) -> str:
    key = store.get("secret_key")
    if not key:
        key = secrets.token_hex(32)
        store.put("secret_key", key)
    return key


def setup_code(store: Store) -> str | None:
    """The code needed to choose the first password, or None once there is one."""
    if store.get("password"):
        return None
    code = store.get("setup_code")
    if not code:
        code = secrets.token_hex(4)
        store.put("setup_code", code)
    return code


def set_password(store: Store, password) -> int:
    if not isinstance(password, str) or not SHORTEST <= len(password) <= 200:
        raise MoneyError(f"Use at least {SHORTEST} characters.")
    version = (store.get("password") or {}).get("version", 0) + 1 + secrets.randbelow(1_000_000)
    store.put("password", {"hash": generate_password_hash(password), "version": version})  # a new version signs out every device
    store.put("setup_code", None)
    return version


def reset(store: Store) -> str:
    store.put("password", None)
    store.put("setup_code", None)
    return setup_code(store)


class Door:
    """Slows down guessing: after five misses, waits a minute, then longer each time."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.misses, self.until = clock, 0, 0.0

    def check(self, right) -> None:
        left = self.until - self.clock()
        if left > 0:
            raise MoneyError(f"Too many tries. Wait {int(left) + 1} seconds.")
        if right():
            self.misses = 0
            return
        self.misses += 1
        if self.misses >= 5:
            self.until = self.clock() + min(60 * 2 ** (self.misses - 5), 900)
        raise MoneyError("That isn't right. Try again.")


def password_ok(store: Store, password) -> bool:
    saved = store.get("password")
    return bool(saved and isinstance(password, str) and len(password) <= 200 and check_password_hash(saved["hash"], password))


def code_ok(store: Store, code) -> bool:
    expected = setup_code(store)
    return bool(expected and isinstance(code, str) and hmac.compare_digest(expected.encode(), code.strip().lower().encode()))
