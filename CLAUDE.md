# myWealth

Personal desktop app (local web server + browser UI) to track bank accounts, expenses, income, transfers and investments, with every amount also shown in EUR.

**The canonical specification is [`docs/SPEC.md`](docs/SPEC.md). Read it before starting any milestone.** `docs/REQUISITI_originali.txt` is the original, informal requirements note (kept for reference only; `docs/SPEC.md` wins on conflicts).

## Privacy rules — non-negotiable

- **Never read, print, search, copy or open the user's real data.** It lives in `%APPDATA%\myWealth\` (Windows) or `~/.mywealth/`, or wherever `MYWEALTH_DATA_DIR` points. Do not run the app against the real data folder, and do not query the real database.
- Develop and test only with `--demo` mode or with temporary data dirs (`tmp_path` in pytest, `MYWEALTH_DATA_DIR` pointing to a temp folder).
- Never add CDNs, external fonts, analytics, telemetry or cloud services. All frontend assets are served locally.
- The only allowed outbound traffic is Yahoo Finance, and requests must contain only tickers/currency pairs and dates — never amounts, account names or other user data. Demo mode makes no network calls at all.
- Smartphone PWA (`mobile/`, SPEC §16): static code only, hosted on GitHub Pages; it makes no network calls after loading, and user data leaves the phone only AES-256-GCM-encrypted via the Web Crypto API. Never put real data, keys or test keys other than the documented test vector in `mobile/` or in the repo. Use only standard Web Crypto primitives — no home-made crypto.
- Bank statements (SPEC §17): never read or use real bank statements as development or test inputs, and never copy statement contents into the repository, logs, prompts or documentation. Parser fixtures belong in `tests/fixtures/statements/` and must be entirely synthetic: invent account-holder and merchant names, IBANs, dates and amounts while retaining only the required file structure. Use temporary test data and `--demo`; do not access the user's real data.
- The server binds only to `127.0.0.1`, checks the `Host` header and requires the per-run `X-MyWealth-Token` header on every API call. Do not weaken these checks.
- Never commit databases, exports, backups, `.mywealth` archives or `.env` files. Never open a real `.mywealth` archive; tests build their own from temporary data.
- Shortcuts, autostart entries and the Brave/Edge app-window profiles are created on the user's machine only by the user (`--install-shortcuts` or Settings). Do not run those commands yourself.

## Commands

- `uv sync` — install dependencies
- `uv run mywealth --demo` — run with synthetic data, no network (use this for development and UI checks)
- `uv run pytest` — run tests
- Statement parser checks: keep fixtures synthetic under `tests/fixtures/statements/`, use a temporary database, then run `uv run pytest` and verify the UI with `uv run mywealth --demo` (never use a real statement or the real data directory).
- The real app (`uv run mywealth`, `mywealth-gui`, the Start-menu shortcut) is run by the user, not by Claude.
- `uv run mywealth --install-shortcuts` / `--uninstall-shortcuts` — Start menu and desktop shortcuts (user only, see [`docs/SPEC.md`](docs/SPEC.md) §13)
- `uv run python tools/make_icon.py` — regenerate `mywealth/web/icon.ico` and the PWA icons in `mobile/icons/` from the mark in `icon.svg` (slow: a few minutes)
- `node --test tests/js/*.test.mjs` — JS tests of the PWA and of the desktop decryption (also run by `uv run pytest` when Node is installed)
- `node tools/make_mobile_vector.mjs` — regenerate the shared test vector `tests/vectors/mobile-v1.*` (published test key only)
- PWA checks: serve `mobile/` locally (`uv run python -m http.server 8792 --bind 127.0.0.1 --directory mobile`) and pair it with a `--demo` instance; never with real data.

## Tech constraints

- Python ≥ 3.10, managed with `uv`.
- Backend: standard-library HTTP server with a JSON API; `sqlite3` from the stdlib for storage.
- QR codes: `segno` (pure Python). Market data: `yfinance` + `pandas`. **`numpy` is pinned to `2.1.3`**: newer versions are blocked by AppLocker/WDAC on the user's machine. Statement `.xlsx` files use `openpyxl` in read-only mode; it is pure Python and must not introduce compiled extensions. If it is unavailable or blocked, follow the standard-library ZIP-reading fallback in [`docs/SPEC.md`](docs/SPEC.md) §17.2. Do not add other dependencies with compiled extensions without asking first (they may be blocked too).
- Frontend: vanilla HTML/CSS/JS, SVG charts, no framework, no build step. Colors only via CSS variables; light and dark themes.
- Reference project: https://github.com/cricci3/PortfolioTracker (same author, MIT). Investment logic and UI (Yahoo access, FX, XIRR, Modified Dietz, charts) should be ported from there and adapted, not added as a dependency.

## Money handling

- Store amounts as integers in minor units; use `Decimal` for calculations. Never use `float` for money.
- Account balances are derived (opening balance + movements), never stored.
- Every transaction stores its EUR exchange rate for its date; historical reports use that snapshot.
- Minor-unit currencies follow ISO 4217 decimals (e.g. JPY has 0).

## Conventions

- Code, identifiers, comments and commit messages in English; UI text in Italian.
- Number display `it-IT` (`1.234,56`); input accepts both `1.234,56` and `1234.56`.
- Schema changes go through versioned migrations.
- Every feature comes with pytest tests on a temporary database.
- UI changes: check them in `--demo` mode, in both themes and at a narrow window width.

## Workflow

- Work one milestone at a time (see [`docs/SPEC.md`](docs/SPEC.md) §11). At the end of each: run the affected tests, verify the UI in `--demo`, and give a short summary of what changed and of any decision taken that the spec didn't cover. Update the milestone status in `TODO.md` only after its implementation and verification are observed; the legacy CSV column-mapping flow does not complete M15a. Keep M15a open until the specified bank-import code, focused tests and demo flow have been verified.
- If the spec is ambiguous on something that touches money (balances, FX, interest, investments), ask before choosing.
