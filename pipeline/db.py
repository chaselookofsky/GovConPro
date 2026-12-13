"""SQLite schema and connection helper."""
import sqlite3

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;

-- Raw per-file aggregates. Each downloaded zip ("src") is loaded as a unit, so a
-- re-downloaded fiscal year simply replaces its own rows.
CREATE TABLE IF NOT EXISTS loaded_files (src TEXT PRIMARY KEY, state TEXT, fy INTEGER, zip_sig TEXT,
    prime_rows INTEGER, sub_rows INTEGER, loaded_at TEXT);
CREATE TABLE IF NOT EXISTS agg_prime (src TEXT, uei TEXT, fy INTEGER, amount REAL, actions INTEGER);
CREATE TABLE IF NOT EXISTS agg_sub (src TEXT, uei TEXT, fy INTEGER, amount REAL, n INTEGER);
CREATE TABLE IF NOT EXISTS agg_naics (src TEXT, uei TEXT, naics TEXT, descr TEXT, amount REAL);
CREATE TABLE IF NOT EXISTS agg_agency (src TEXT, uei TEXT, agency TEXT, amount REAL);
CREATE TABLE IF NOT EXISTS agg_subprime (src TEXT, uei TEXT, prime_name TEXT, amount REAL);
CREATE INDEX IF NOT EXISTS ix_agg_prime_src ON agg_prime(src);
CREATE INDEX IF NOT EXISTS ix_agg_sub_src ON agg_sub(src);
CREATE INDEX IF NOT EXISTS ix_agg_naics_src ON agg_naics(src);
CREATE INDEX IF NOT EXISTS ix_agg_agency_src ON agg_agency(src);
CREATE INDEX IF NOT EXISTS ix_agg_subprime_src ON agg_subprime(src);

-- Latest known details for each recipient (a single registered entity / UEI).
CREATE TABLE IF NOT EXISTS recipients (uei TEXT PRIMARY KEY, name TEXT, parent_uei TEXT, parent_name TEXT,
    address TEXT, city TEXT, state TEXT, zip TEXT, county TEXT, phone TEXT, last_date TEXT, dba TEXT,
    small INTEGER, woman INTEGER, veteran INTEGER, sdvosb INTEGER, c8a INTEGER, hubzone INTEGER, minority INTEGER);
CREATE TABLE IF NOT EXISTS officers (uei TEXT, name TEXT, last_date TEXT, PRIMARY KEY (uei, name));

-- Rolled up to parent company; rebuilt from the tables above after each load.
CREATE TABLE IF NOT EXISTS companies (id TEXT PRIMARY KEY, name TEXT, dba TEXT, hq_uei TEXT, hq_inferred INTEGER,
    address TEXT, city TEXT, state TEXT, zip TEXT, county TEXT, lat REAL, lon REAL,
    total_prime REAL, total_sub REAL, latest_fy INTEGER, rev_latest REAL, prime_latest REAL, sub_latest REAL,
    rev_prior REAL, rev_peak REAL, first_fy INTEGER, last_fy INTEGER, n_locations INTEGER,
    small INTEGER, woman INTEGER, veteran INTEGER, sdvosb INTEGER, c8a INTEGER, hubzone INTEGER, minority INTEGER,
    top_naics TEXT, top_agency TEXT, size_band TEXT);
CREATE TABLE IF NOT EXISTS company_fy (id TEXT, fy INTEGER, prime REAL, sub REAL, PRIMARY KEY (id, fy));
CREATE TABLE IF NOT EXISTS company_locations (id TEXT, uei TEXT, name TEXT, address TEXT, city TEXT, state TEXT,
    zip TEXT, lat REAL, lon REAL, prime REAL, sub REAL, is_hq INTEGER);
CREATE INDEX IF NOT EXISTS ix_company_locations ON company_locations(id);
CREATE TABLE IF NOT EXISTS company_naics (id TEXT, naics TEXT, descr TEXT, amount REAL);
CREATE INDEX IF NOT EXISTS ix_company_naics ON company_naics(id);
CREATE TABLE IF NOT EXISTS company_agencies (id TEXT, agency TEXT, amount REAL);
CREATE INDEX IF NOT EXISTS ix_company_agencies ON company_agencies(id);
CREATE TABLE IF NOT EXISTS company_primes (id TEXT, prime_name TEXT, amount REAL);
CREATE INDEX IF NOT EXISTS ix_company_primes ON company_primes(id);

-- SAM.gov registration details (points of contact etc.), cached per UEI.
CREATE TABLE IF NOT EXISTS sam_entities (uei TEXT PRIMARY KEY, fetched_at TEXT, found INTEGER, data TEXT);
CREATE TABLE IF NOT EXISTS sam_usage (day TEXT PRIMARY KEY, requests INTEGER);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- Bankers' own work. Keyed by company id (the parent UEI), so it survives every data rebuild;
-- the pipeline never writes to these tables.
CREATE TABLE IF NOT EXISTS bankers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, email TEXT,
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT);
CREATE TABLE IF NOT EXISTS relationships (company_id TEXT PRIMARY KEY, status TEXT NOT NULL, owner_id INTEGER,
    note TEXT, updated_at TEXT, updated_by INTEGER);
CREATE INDEX IF NOT EXISTS ix_relationships_owner ON relationships(owner_id);
CREATE TABLE IF NOT EXISTS relationship_history (id INTEGER PRIMARY KEY AUTOINCREMENT, company_id TEXT,
    status TEXT, owner_id INTEGER, note TEXT, changed_at TEXT, changed_by INTEGER);
CREATE INDEX IF NOT EXISTS ix_relationship_history ON relationship_history(company_id);
CREATE TABLE IF NOT EXISTS lists (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, created_by INTEGER,
    created_at TEXT);
CREATE TABLE IF NOT EXISTS list_items (list_id INTEGER, company_id TEXT, added_at TEXT, added_by INTEGER,
    PRIMARY KEY (list_id, company_id));
CREATE INDEX IF NOT EXISTS ix_list_items_company ON list_items(company_id);
-- Website and LinkedIn addresses a banker confirmed for a company.
CREATE TABLE IF NOT EXISTS company_links (company_id TEXT PRIMARY KEY, website TEXT, linkedin TEXT,
    updated_at TEXT, updated_by INTEGER);
"""


def connect(path=None) -> sqlite3.Connection:
    path = path or config.DB_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    _migrate(con)
    return con


# Columns added after the first release; CREATE TABLE IF NOT EXISTS doesn't add them to an existing database.
ADDED_COLUMNS = {"recipients": {"dba": "TEXT"}, "companies": {"dba": "TEXT"}}


def _migrate(con):
    for table, cols in ADDED_COLUMNS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
                if table == "recipients":
                    # DBA names arrive with newly loaded files: make the next scheduled refresh run right away
                    # so the two newest fiscal years are re-downloaded with them.
                    con.execute("DELETE FROM meta WHERE key='last_refresh'")
    con.commit()


def set_meta(con, key, value):
    con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, str(value)))
    con.commit()


def get_meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default
