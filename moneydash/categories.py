"""Sorts transactions into categories with plain keyword rules. Your own choices always win."""
from __future__ import annotations

import re
from datetime import date

from .store import Store

TRANSFER, NONE = "Transfer", "Uncategorized"
INCOME = ("Income", "Interest & dividends")
# First match wins, so narrower words come before broader ones. Edges are word edges unless a * says otherwise.
WORDS: list[tuple[str, str]] = [
    (TRANSFER, "transfer|xfer|online pmt|autopay payment|payment thank you|payment - thank|credit card pmt|credit card payment|"
               "card payment|transferred to|transferred from|core account|you bought|you sold|epay|fid bkg svc|fidelity moneyline|moneyline|brokerage|acctverify"),
    ("Interest & dividends", "interest paid|interest payment|interest credit|dividend*|apy earned|interest earned"),
    ("Income", "payroll|direct dep*|dir dep|salary|ssa treas|tax ref|tax refund|irs treas|franchise tax bd|edd "),
    ("Fees", "fee|overdraft|nsf|finance charge|interest charge*|service charge"),
    ("Cash", "atm|cash withdrawal|withdrawal cash"),
    ("Subscriptions", "netflix|spotify|hulu|disney plus|disneyplus|youtube*|apple.com/bill|icloud|amazon prime|prime video|"
                      "max.com|hbo*|audible|patreon|openai|chatgpt|anthropic|claude.ai|adobe|microsoft*365|google one|google storage|"
                      "dropbox|nytimes|peacock|paramount*|crunchyroll|twitch|xbox|playstation*|nintendo"),
    ("Dining", "restaurant*|cafe|coffee|starbucks|mcdonald*|chipotle|taco*|pizza*|in-n-out|in n out|burger*|grill|doordash|uber eats|"
               "ubereats|grubhub|postmates|panda express|chick-fil-a|subway|wendy*|dunkin*|sushi|ramen|bakery|bar|brewery|"
               "peet*|panera|jack in the box|raising cane*|wingstop|boba|tst"),
    ("Groceries", "vons|ralphs|trader joe*|whole foods|wholefds|albertsons|safeway|kroger|aldi|sprouts|stater bros|food 4 less|"
                  "smart & final|smart and final|grocery outlet|gelson*|pavilions|northgate|superior grocers|costco whse|"
                  "winco|market basket|publix|grocery|supermarket|h mart|99 ranch|instacart|farmers market"),
    ("Gas & fuel", "chevron|shell oil|shell service|arco|exxon*|mobil|valero|costco gas|sinclair|conoco|texaco|circle k|"
                   "gas station|chargepoint|electrify america|tesla supercharger|evgo"),
    ("Transport", "uber|lyft|metrolink|amtrak|metro|parking|parkmobile|fastrak|the toll roads|toll|waymo|taxi|bird|lime"),
    ("Auto", "autozone|o'reilly|oreilly auto|pep boys|jiffy lube|tire*|dmv|car wash|carwash|smog|auto repair|auto parts|toyota|honda"),
    ("Insurance", "insurance|geico|state farm|progressive|allstate|aaa|mercury ins*|farmers ins*|usaa|lemonade|metlife"),
    ("Housing", "rent|mortgage|hoa|apartment*|property mgmt|property management|realty"),
    ("Phone & internet", "verizon|t-mobile|tmobile|at&t|att|spectrum|comcast|xfinity|frontier|mint mobile|visible|cox comm*|google fi"),
    ("Utilities", "edison|socal edison|sce|ladwp|socalgas|socal gas|so cal gas|pg&e|sdge|water|electric|power|sewer|waste management|"
                  "athens services|trash|utilities|utility"),
    ("Health", "pharmacy|cvs*|walgreens|rite aid|kaiser|medical|dental|dentist|doctor|hospital|clinic|optometr*|vision|labcorp|"
               "quest diagnostics|therapy|fitness|gym|24 hour fitness|la fitness|planet fit*|equinox"),
    ("Travel", "airlines|airways|southwest|delta air*|united air*|american air*|alaska air*|jetblue|hotel*|marriott|hilton|hyatt|"
               "airbnb|vrbo|expedia|booking.com|hertz|avis|enterprise rent*|national car"),
    ("Entertainment", "amc|regal|cinema*|theatre|theater|ticketmaster|stubhub|steam|steamgames|eventbrite|disneyland|universal studios|bowl*|museum"),
    ("Education", "tuition|university|college|udemy|coursera|student loan|nelnet|navient|mohela|aidvantage"),
    ("Pets", "petco|petsmart|chewy|veterinar*|vet|animal hospital"),
    ("Home", "home depot|lowe's|lowes|ikea|ace hardware|wayfair|bed bath|harbor freight"),
    ("Shopping", "amazon*|amzn*|target|walmart|wal-mart|costco|best buy|ebay|etsy|apple store|macy*|nordstrom*|ross|tj maxx|marshalls|"
                 "old navy|gap|nike|uniqlo|h&m|shein|temu|sephora|ulta|dollar tree|b&h|newegg|micro center"),
    ("Gifts & donations", "donation|charity|red cross|goodwill|salvation army|church|gofundme"),
    ("Taxes", "irs|usataxpymt|ftb|franchise tax*|property tax|turbotax|h&r block"),
]
CATEGORIES = [c for c, _ in WORDS] + ["Other"]


def _pattern(words: str) -> re.Pattern:
    parts = [re.escape(w.strip()).replace(r"\*", r"[\w.']*") for w in words.split("|")]
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(parts) + r")(?![a-z0-9])")


RULES = [(c, _pattern(w)) for c, w in WORDS]
# How the Fidelity Visa appears in the account that pays it. Elan issues the card, so most wordings don't say Fidelity.
CARD = _pattern("cardmember serv*|elan fin*|elan cardsvc*|fidelity rewards*|fidelity visa|fidelity credit card")
BROKER = {"DIVIDEND": INCOME[1], "SUBSTITUTE_DIVIDEND": INCOME[1], "INTEREST": INCOME[1], "CAPITAL_GAINS_LONG": INCOME[1],
          "CAPITAL_GAINS_SHORT": INCOME[1], "FEE": "Fees", "TAX": "Taxes"}
TRADES = {"BUY", "SELL", "BUY_TO_OPEN", "BUY_TO_CLOSE", "SELL_TO_OPEN", "SELL_TO_CLOSE", "REI", "STOCK_DIVIDEND", "SPLIT", "ADJUSTMENT",
          "OPTIONEXPIRATION", "OPTIONASSIGNMENT", "OPTIONEXERCISE", "EXTERNAL_ASSET_TRANSFER_IN", "EXTERNAL_ASSET_TRANSFER_OUT"}
_NOISE = re.compile(r"\b(pos|direct|debit|credit|card|purchase|pur|checkcard|visa|recurring|ach|ppd|web|id|ref|des|withdrawal|deposit|"
                    r"point of sale|pending|sq|tst|pp|paypal|co|inc|llc|x+\d*)\b")


def payee(description: str) -> str:
    """A steadier name for who was paid: no store numbers, dates or card wording."""
    s = description.lower().replace("*", " ")
    first, _, rest = s.strip().partition(" ")
    keep = re.fullmatch(r"\d{1,2}(-[a-z]+)?", first)  # 24 Hour Fitness, 7-Eleven
    s = (first + " " if keep else " ") + re.sub(r"\S*\d\S*", " ", rest if keep else s)
    s = re.sub(r"[^a-z0-9&'. -]", " ", s)
    s = _NOISE.sub(" ", s)
    words = [w.strip(".-'") for w in s.split()]
    words = [w for w in words if w]
    return " ".join(words[:3]) or description.lower().strip()


def automatic(description: str, amount: int, kind: str = "bank", type_: str = "") -> str:
    if type_ in BROKER:
        return BROKER[type_]
    if type_ in TRADES or kind == "investment":  # money moved in or out of an investment account is not spending
        return TRANSFER
    text = description.lower()
    if kind == "bank" and CARD.search(text):
        return TRANSFER if amount < 0 else INCOME[0]  # paying the card, whose purchases are already counted, or cash back from it
    for category, pattern in RULES:
        if pattern.search(text):
            if category == "Income" and amount < 0:
                continue
            return category
    return TRANSFER if type_ == "TRANSFER" else NONE


def sort_all(store: Store) -> None:
    """Applies your saved payee rules, then the keywords, to everything you have not sorted by hand."""
    mine = {r["payee"]: r["category"] for r in store.all("SELECT * FROM rules")}
    rows = store.all("SELECT t.id, t.description, t.amount, t.type, t.category, t.day, t.account_id, a.kind FROM transactions t "
                     "JOIN accounts a ON a.id=t.account_id WHERE t.by_you=0 ORDER BY t.day, t.id")
    new = {}
    for r in rows:
        new[r["id"]] = mine.get(payee(r["description"])) if r["kind"] in ("bank", "credit") else None
        if new[r["id"]] is None:
            new[r["id"]] = automatic(r["description"], r["amount"], r["kind"], r["type"])
    _pair_transfers(rows, new, mine)
    with store.db:
        store.db.executemany("UPDATE transactions SET category=? WHERE id=?",
                             [(new[r["id"]], r["id"]) for r in rows if new[r["id"]] != r["category"]])


_MOVE = re.compile(r"transfer|xfer|payment|pymt|pmt|autopay|thank you|fidelity|deposit|withdrawal|zelle|ach")


def _pair_transfers(rows: list[dict], new: dict[int, str], mine: dict[str, str]) -> None:
    """The same amount leaving one of your accounts and reaching another within five days is a transfer,
    as long as at least one side's wording sounds like money being moved and neither side is already sorted."""
    spare: dict[int, list[dict]] = {}
    for r in rows:
        if new[r["id"]] in (NONE, TRANSFER) and payee(r["description"]) not in mine:
            spare.setdefault(r["amount"], []).append(r)
    for amount, outs in spare.items():
        if amount >= 0:
            continue
        ins = spare.get(-amount, [])
        for o in outs:
            for i in ins:
                days = abs((date.fromisoformat(o["day"]) - date.fromisoformat(i["day"])).days)
                words = _MOVE.search(o["description"].lower()) or _MOVE.search(i["description"].lower())
                if days <= 5 and o["account_id"] != i["account_id"] and words:
                    new[o["id"]] = new[i["id"]] = TRANSFER
                    ins.remove(i)
                    break
