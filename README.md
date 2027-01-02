# Money

A private dashboard for net worth, spending, budgets, savings goals, subscriptions and investments. It reads accounts and keeps
records. It can't move money or place trades.

- **Fidelity** comes from [SnapTrade](https://snaptrade.com/personal) with a free personal key. SnapTrade refreshes accounts
  about once a day. The app checks every six hours.
- **A Fidelity Cash Management account** counts as a debit card account, so its purchases show under Spending. Change that with
  **Manage accounts > Edit** if you use it differently.
- **Other banks and cards** can come from files you download from online banking: QFX, OFX or CSV.
- **Anything else**, like a car, a house or a loan, can be entered by hand.

## Try it with made-up data

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt pytest pytest-xdist
.\.venv\Scripts\python -m moneydash.web demo
```

Open http://localhost:8091. The demo has no password, takes no real files, and only answers on this PC.

## Set up SnapTrade

1. Make a personal account at https://dashboard.snaptrade.com/signup and turn on two-factor sign-in.
2. Connect Fidelity in that dashboard. Choose read-only if it asks.
3. Create a personal API key at https://dashboard.snaptrade.com/api-key. It gives you a client ID and a consumer key.

## Run it in Portainer

1. Create a stack with the **Web editor** and paste in `docker-compose.yml`.
2. Add `SNAPTRADE_CLIENT_ID` and `SNAPTRADE_CONSUMER_KEY` under **Environment variables**, then deploy.
3. Open the container's log and copy the setup code.
4. Open `http://your-server:8091`, enter the code and choose a password.

To update later, open the stack's editor and choose **Update the stack** with the option to pull the image again.

Forgot the password? In Portainer, open the container's console and run `python -m moneydash.web reset-password`.

## Research page (optional)

It helps you look into a stock before you buy it. It needs the [value bot](https://github.com/dccorey311/value-bot): set
`VALUEBOT_URL` to its address, like `http://192.168.1.10:8090`.

- **Watchlist**: add any ticker the SEC knows. This is the value bot's watchlist, shown here.
- **Before you buy**: open a stock for its price, estimated worth and growth figures, then plain questions about them. Each is
  graded Good sign, Okay or Caution by the value bot's own rules, which haven't been tested against past results.
- **Decision journal**: write down why you would or wouldn't buy. The price that day is saved, and later compared with the
  S&P 500. The journal stays in this app's database. A stock split throws its figures off.
- **Headlines** from Seeking Alpha's public feeds, each linking back to Seeking Alpha. They're for your personal use only, so don't
  publish them. They're refreshed at most once an hour, never saved, and never given to Claude.
- **Briefs** written by Claude from a company's last two annual reports. Set `ANTHROPIC_API_KEY` in the value bot's stack, not here.
  The value bot holds the monthly spending cap.

Only tickers are sent out, never balances or journal notes. Seeking Alpha can see which tickers are asked for, and the value bot
has no password, so anyone on your network can see its watchlist. None of this is advice to buy or sell.

## Keeping it safe

- This repository is public. Never commit keys, bank files or the database. `.gitignore` leaves out the usual ones.
- Don't open port 8091 to the internet. To use it away from home, connect through a VPN such as Tailscale.
- On plain `http://`, the password crosses your home network unencrypted. With an https address in front, set `HTTPS_ONLY` to `1`.
- The SnapTrade key stays in Portainer's settings and is never saved in the app's database.
- The database (`money.sqlite3` in the `money-data` volume) isn't encrypted. Protect any backups of it.

## How the figures work

- **Bank and card balances** start from the latest balance in a file and add the transactions after it. If the balances in two
  files don't agree with the transactions between them, the Manage accounts page says so.
- **Fidelity balance history** starts the day SnapTrade is connected. Earlier balances aren't filled in, but earlier transactions are.
- **The change beside an investment account** is its latest market move. It's left out when money went in or out around that day, because
  the two can't be told apart.
- **IRA deposits** are counted by the day they were made. The limits are for people under 50 and sit in `IRA_LIMITS` in `insights.py`, which
  needs a new line each year.
- **Transfers** between your own accounts don't count as income or spending.
- **Paying the Fidelity Visa** from your Cash Management account counts as a transfer, because the purchases are counted already. Cash back
  from the card counts as income.
- **Categories** come from keywords. Change one and the app offers to do the same for everything from that payee.
- **Repeating payments** are found by pattern and can be wrong. Choose **Not regular** to drop one.
- **Safe to spend** is cash in bank and debit accounts, less what you owe on cards, what you've set aside for goals, and the bills
  expected before your next paycheck. If no regular paycheck is found, it counts bills for the next 30 days. When a bill varies,
  it uses the latest or the usual amount, whichever is higher.
- **Goals** only keep track. They never move money, and the dates assume no interest or growth.
- **The S&P 500 comparison** takes deposits and withdrawals out of your return. It starts once there's a week of Fidelity
  balances. Daily closes come from [FRED](https://fred.stlouisfed.org/series/SP500) with no key, and nothing about you is sent.
  They leave out dividends, so they're a little lower than an index fund's real return.
- **Bonds and futures** show no value of their own, because SnapTrade doesn't say how their prices are quoted. They still count
  in the account's balance.
- Accounts in other currencies are listed but left out of the totals.

## Tests

```powershell
.\.venv\Scripts\python -m pytest -q -n 4
```
