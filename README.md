# GovConPro

A phone-friendly web app for bankers to find and prospect federal contractors.
It pulls every public prime contract and subcontract from [USAspending.gov](https://www.usaspending.gov),
rolls them up to the parent company, and shows them as a sortable list and a map, with each
company's federal dollars by fiscal year (prime vs. sub), locations, agencies, NAICS codes,
executives and SAM.gov registration contacts.

States: the East Coast from Maine to Florida, plus DC, PA, WV, AL, MS, LA and TX (22 in all; set by `GOVCON_STATES`).

## How it works

```
USAspending bulk download ──► pipeline/download.py   one zip per state per fiscal year (FY2001 → today)
                         ──► pipeline/load.py       streams each zip into per-file totals (SQLite)
                         ──► pipeline/rollup.py     recipients → parent companies, HQ + other locations
SAM.gov entity API       ──► pipeline/sam.py        website, registration, points of contact
                              app/server.py          JSON API + the single-page app in app/static/
```

* **Federal $** for a company = prime contract obligations + subcontract dollars reported to it, per
  fiscal year (Oct–Sep). It is federal revenue only, not total revenue.
* **Area totals** count prime dollars only, because subcontract dollars are already inside the prime's total.
* **Subcontracts** start in FY2010 and are self-reported by primes. Reports bigger than their prime award, and
  exact duplicates, are dropped.
* **Parent company** comes from USAspending's parent UEI. The HQ is the parent's registered address; when the
  parent has no contracts in the loaded states, the company's largest location is used and marked "HQ inferred".
* **Size bands** use the best of the last three complete fiscal years. The default view hides $2B+ companies.
* **Refresh:** weekly. The two newest fiscal years are re-downloaded each time; older years are loaded once.
* **SAM.gov** personal API keys allow 10 requests/day (1,000 with a SAM.gov role). Each request looks up 10
  companies; the app spends the daily budget on the largest target-size companies and keeps 2 for on-demand lookups.

## Working the book

* **Who's using the app:** tap the round initials button (top right) and pick or add your name. It's saved on that
  device and stamped on every change you make. Everyone still opens the app with the one shared access code.
* **Relationship designation** (on each company page): UQP, Prospect, Client, Former Client or Archive. Every company
  is **UQP by default** until someone designates it otherwise; "Reset to UQP" puts it back.
  * **Prospect** must have an account owner (defaults to you).
  * **Former Client** needs a note saying why they left; **Archive** needs a note saying why it was archived.
  * Every change is kept in the company's history. Archived companies are hidden from the List and Map unless you
    filter for Archive (they still show inside custom lists).
* **Mine:** the companies where you're the account owner, filterable by designation.
* **Lists:** custom lists the whole team shares. Add a company from its page, or in bulk with **+ Add companies by
  criteria** (relationship, HQ state, city, ZIP or ZIP prefix, and a latest-FY federal $ range such as 5M to 250M).
  The form shows how many companies match before you add them; companies already on the list are skipped. "Add these
  to a list" on Search starts the same form from your current search. Lists can be renamed, deleted or downloaded as CSV.
* **Search filters** also include HQ city, ZIP and the federal $ range.
* **Distance:** "📍 Near me" asks the browser for your location, then sorts nearest-first (Search → List) or zooms to you (Search → Map).
  Filters → *Distance from me* limits results to 5–100 miles; cards, map pop-ups and company pages show miles away
  with a Directions link. Your location stays in your browser; it is only sent with searches to sort by distance.

Designations, bankers and lists live in their own tables, keyed by parent UEI, so the weekly data refresh never
touches them.

## Map tiles

The basemap uses OpenStreetMap's tile server, which needs no key and is fine for a small team. For heavier use, sign
up for a tile provider (MapTiler, Stadia, etc.) and set `MAP_TILE_URL` (e.g.
`https://api.maptiler.com/maps/streets-v2/{z}/{x}/{y}.png?key=YOUR_KEY`) and `MAP_TILE_ATTRIBUTION` in Render.

## Hosting on Render

`render.yaml` defines one Starter web service ($7/month) with a 5 GB disk ($0.25/GB/month) at `/var/data`.
On Render: **New → Blueprint**, pick this repo, then fill in:

| Variable | What to enter |
|---|---|
| `APP_ACCESS_CODE` | The password for opening the app |
| `SAM_API_KEY` | Your SAM.gov Public API Key (sam.gov → profile → Public API Key) |

The first start downloads everything (several hours for all years); the app fills in as files arrive, newest
years first. To add states later, change `GOVCON_STATES` in Render's Environment tab (e.g. `DC,MD,VA,PA,DE`).

## Running locally

```bash
pip install -r requirements.txt
GOVCON_STATES=DC GOVCON_FIRST_FY=2024 python -m pipeline.run     # small sample
uvicorn app.server:app --reload                                   # http://localhost:8000
python -m pytest -q tests
```

Useful settings: `GOVCON_DATA_DIR` (default `./data`), `GOVCON_FIRST_FY` (default 2001),
`GOVCON_AUTO_REFRESH=0` to stop the server from refreshing on its own, `GOVCON_KEEP_ZIPS=1` to keep raw downloads.

## Contract-update alerts

Every company with an account owner is checked against USAspending once a day (`pipeline/alerts.py`, run as its
own process after 11:00 UTC). New prime contract actions are found by the date the record last changed, so Defense
Department actions, which USAspending publishes about 90 days after signing, show up the day they appear.
Subcontracts are found by subaward date. A company is checked right away when it is first assigned, going back 3 months. Each banker sees
their own updates under the bell icon; "Show" ($25K+ by default) is remembered on each device.
