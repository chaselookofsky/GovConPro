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
    address TEXT, city TEXT, state TEXT, zip TEXT, county TEXT, phone TEXT, last_date TEXT,
    small INTEGER, woman INTEGER, veteran INTEGER, sdvosb INTEGER, c8a INTEGER, hubzone INTEGER, minority INTEGER);
CREATE TABLE IF NOT EXISTS officers (uei TEXT, name TEXT, last_date TEXT, PRIMARY KEY (uei, name));

-- Rolled up to parent company; rebuilt from the tables above after each load.
CREATE TABLE IF NOT EXISTS companies (id TEXT PRIMARY KEY, name TEXT, hq_uei TEXT, hq_inferred INTEGER,
    address TEXT, city TEXT, state TEXT, zip TEXT, county TEXT, lat REAL, lon REAL,
    total_prime REAL, total_sub REAL, latest_fy INTEGER, rev_latest REAL, prime_latest REAL, sub_latest REAL,
    rev_prior REAL, rev_peak REAL, first_fy INTEGER, last_fy INTEGER, n_locations INTEGER,
    small INTEGER, woman INTEGER, veteran INTEGER, sdvosb INTEGER, c8a INTEGER, hubzone INTEGER, minority INTEGER,
    top_naics TEXT, top_agency TEXT, size_band TEXT, active3 INTEGER DEFAULT 1);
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

-- Contract-update alerts for companies with an account owner (see pipeline/alerts.py).
CREATE TABLE IF NOT EXISTS alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, company_id TEXT, kind TEXT, ukey TEXT UNIQUE,
    award_id TEXT, mod TEXT, action_date TEXT, amount REAL, agency TEXT, description TEXT, recipient_name TEXT,
    prime_name TEXT, award_key TEXT, found_at TEXT);
CREATE INDEX IF NOT EXISTS ix_alerts_company ON alerts(company_id);
CREATE INDEX IF NOT EXISTS ix_alerts_found ON alerts(found_at);
CREATE TABLE IF NOT EXISTS alert_reads (banker_id INTEGER, alert_id INTEGER, PRIMARY KEY (banker_id, alert_id));
CREATE TABLE IF NOT EXISTS alert_watch (company_id TEXT PRIMARY KEY, since TEXT, checked_at TEXT);
"""


def connect(path=None) -> sqlite3.Connection:
    path = path or config.DB_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    _migrate(con)
    return con


def _migrate(con):
    """Bring an existing database up to date with columns added after it was created."""
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(companies)")}
        if "active3" not in cols:
            con.execute("ALTER TABLE companies ADD COLUMN active3 INTEGER DEFAULT 1")
            con.commit()
        if get_meta(con, "active3_v") != "1":
            set_active3(con)
            set_meta(con, "active3_v", "1")
    except sqlite3.OperationalError as e:  # e.g. a data refresh holds the write lock; try again next time
        if "locked" not in str(e):
            raise


def set_active3(con, latest_fy=None):
    """active3 = 1 if the company had federal dollars in any of the last 3 complete fiscal years or the
    current year so far. Companies without it are archived automatically (see STATUS_SQL in the server)."""
    if latest_fy is None:
        latest_fy = int(get_meta(con, "latest_fy", config.current_fy() - 1))
    con.execute("""UPDATE companies SET active3 = EXISTS (
                       SELECT 1 FROM company_fy f WHERE f.id = companies.id AND f.fy >= ? AND f.prime + f.sub > 0)""",
                (latest_fy - 2,))
    con.commit()


def set_meta(con, key, value):
    con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, str(value)))
    con.commit()


def get_meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default
