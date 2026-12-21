"""Roll recipients (individual UEIs) up to parent companies and build the tables the app reads.

Written to run in a small amount of memory: the heavy grouping happens inside SQLite, and
companies are built one at a time from a sorted stream instead of loading every recipient
into Python at once. (The first version peaked near 900 MB on full DC/MD/VA history.)
"""
import csv
import logging
import re
from itertools import groupby
from pathlib import Path

from . import config, db

log = logging.getLogger("rollup")

PLACEHOLDER = re.compile(r"MISCELLANEOUS|UNDISCLOSED|REDACTED DUE TO PII|MULTIPLE RECIPIENTS", re.I)
FLAGS = ("small", "woman", "veteran", "sdvosb", "c8a", "hubzone", "minority")
BATCH = 2000

# ZIP code -> (lat, lon) centroids, from the MIT-licensed `zipcodes` package (exported to a small CSV
# so the server doesn't hold that package's 60 MB dataset in memory).
_ZIPS = None


def geocode_zip(z):
    global _ZIPS
    if _ZIPS is None:
        _ZIPS = {}
        with open(Path(__file__).with_name("zip_centroids.csv"), newline="") as f:
            for row in csv.DictReader(f):
                _ZIPS[row["zip"]] = (float(row["lat"]), float(row["lon"]))
    return _ZIPS.get(z or "", (None, None))


def size_band(v):
    if v >= 2e9:
        return "$2B+"
    if v >= 250e6:
        return "$250M-2B"
    if v >= 50e6:
        return "$50-250M"
    if v >= 10e6:
        return "$10-50M"
    if v >= 1e6:
        return "$1-10M"
    return "Under $1M"


def _is_placeholder(name):
    return 1 if PLACEHOLDER.search(name or "") else 0


COMPANY_COLS = ["id", "name", "hq_uei", "hq_inferred", "address", "city", "state", "zip", "county", "lat", "lon",
                "total_prime", "total_sub", "latest_fy", "rev_latest", "prime_latest", "sub_latest", "rev_prior",
                "rev_peak", "first_fy", "last_fy", "n_locations", *FLAGS, "top_naics", "top_agency", "size_band", "active3"]


def rebuild(con):
    latest_fy = config.current_fy() - 1  # most recent complete fiscal year
    con.create_function("is_placeholder", 1, _is_placeholder, deterministic=True)
    con.execute("PRAGMA temp_store=FILE")  # big sorts spill to disk, not RAM
    con.execute("PRAGMA cache_size=-16000")  # ~16 MB page cache

    # 1. Each recipient's company (its parent, or itself) and all-years totals, in a temp table.
    con.executescript("""
        DROP TABLE IF EXISTS temp.ufy;
        CREATE TEMP TABLE ufy AS
            SELECT uei, fy, SUM(amount) prime, 0.0 sub FROM agg_prime GROUP BY uei, fy;
        INSERT INTO temp.ufy SELECT uei, fy, 0.0, SUM(amount) FROM agg_sub GROUP BY uei, fy;
        DROP TABLE IF EXISTS temp.rt;
        CREATE TEMP TABLE rt (uei TEXT PRIMARY KEY, cid TEXT, p REAL, s REAL);
        INSERT INTO temp.rt
            SELECT t.uei,
                   CASE WHEN COALESCE(r.parent_uei, '') = '' OR is_placeholder(r.parent_name) THEN t.uei ELSE r.parent_uei END,
                   t.p, t.s
            FROM (SELECT uei, SUM(prime) p, SUM(sub) s FROM temp.ufy GROUP BY uei) t
            JOIN recipients r ON r.uei = t.uei
            WHERE NOT is_placeholder(r.name);
        CREATE INDEX temp.ix_rt_cid ON rt(cid);
    """)

    with con:
        for t in ("companies", "company_fy", "company_locations", "company_naics", "company_agencies", "company_primes"):
            con.execute(f"DELETE FROM {t}")

        # 2. Company dollars by fiscal year.
        con.execute("""INSERT INTO company_fy
                       SELECT rt.cid, u.fy, SUM(u.prime), SUM(u.sub) FROM temp.ufy u JOIN temp.rt ON rt.uei = u.uei
                       GROUP BY rt.cid, u.fy""")

        # 3. Top NAICS codes, agencies and prime partners per company (top 8 each), ranked inside SQLite.
        for table, src, key_cols, key_sel in (
                ("company_naics", "agg_naics", "naics, descr", "a.naics, MAX(a.descr)"),
                ("company_agencies", "agg_agency", "agency", "a.agency"),
                ("company_primes", "agg_subprime", "prime_name", "a.prime_name")):
            group = key_cols.split(",")[0]
            con.execute(f"""
                INSERT INTO {table}
                SELECT cid, {key_cols}, amount FROM (
                    SELECT rt.cid cid, {key_sel.replace('MAX(a.descr)', 'MAX(a.descr) descr')}, SUM(a.amount) amount,
                           ROW_NUMBER() OVER (PARTITION BY rt.cid ORDER BY SUM(a.amount) DESC) rn
                    FROM {src} a JOIN temp.rt ON rt.uei = a.uei
                    GROUP BY rt.cid, a.{group})
                WHERE rn <= 8 AND amount > 0""")

        # 4. Companies and their locations, built one company at a time from a stream sorted by company.
        read = con.cursor()
        read.execute("""SELECT rt.cid, rt.uei, rt.p, rt.s, r.* FROM temp.rt JOIN recipients r ON r.uei = rt.uei
                        ORDER BY rt.cid""")
        fy_cur = con.cursor()
        companies, locs, n = [], [], 0
        for cid, grp in groupby(read, key=lambda row: row[0]):
            members = [dict(r) for r in grp]
            ueis = {m["uei"] for m in members}
            if cid in ueis:
                hq, inferred = next(m for m in members if m["uei"] == cid), 0
            else:
                parent = con.execute("SELECT * FROM recipients WHERE uei=?", (cid,)).fetchone()
                if parent:
                    hq, inferred = dict(parent), 0
                else:
                    hq, inferred = max(members, key=lambda m: m["p"] + m["s"]), 1
            newest = max(members, key=lambda m: m["last_date"] or "")
            name = (hq["name"] or newest["parent_name"]) if not inferred else newest["parent_name"]
            years = {fy: (p, s) for fy, p, s in fy_cur.execute("SELECT fy, prime, sub FROM company_fy WHERE id=?", (cid,))}
            rev = lambda fy: sum(years[fy]) if fy in years else 0.0
            fys = sorted(fy for fy, (p, s) in years.items() if p or s)
            flags = {f: max(m[f] or 0 for m in members) for f in FLAGS}
            flags["small"] = hq["small"] or 0
            lat, lon = geocode_zip(hq["zip"])
            companies.append({
                "id": cid, "name": name, "hq_uei": hq["uei"], "hq_inferred": inferred,
                "address": hq["address"], "city": hq["city"], "state": hq["state"], "zip": hq["zip"], "county": hq["county"],
                "lat": lat, "lon": lon,
                "total_prime": sum(p for p, _ in years.values()), "total_sub": sum(s for _, s in years.values()),
                "latest_fy": latest_fy, "rev_latest": rev(latest_fy),
                "prime_latest": years.get(latest_fy, (0.0, 0.0))[0], "sub_latest": years.get(latest_fy, (0.0, 0.0))[1],
                "rev_prior": rev(latest_fy - 1), "rev_peak": max((p + s for p, s in years.values()), default=0.0),
                "first_fy": fys[0] if fys else None, "last_fy": fys[-1] if fys else None, "n_locations": len(members),
                **flags, "top_naics": "", "top_agency": "",
                "size_band": size_band(max(rev(latest_fy), rev(latest_fy - 1), rev(latest_fy - 2))),
                # Federal dollars in any of the last 3 complete fiscal years or the current one so far.
                "active3": int(any(fy >= latest_fy - 2 and p + s > 0 for fy, (p, s) in years.items())),
            })
            for m in members:
                la, lo = geocode_zip(m["zip"])
                locs.append((cid, m["uei"], m["name"], m["address"], m["city"], m["state"], m["zip"], la, lo,
                             m["p"], m["s"], int(m["uei"] == hq["uei"])))
            if len(companies) >= BATCH:
                n += _flush(con, companies, locs)
        n += _flush(con, companies, locs)

        # 5. Headline NAICS and agency for the list view.
        con.execute("""UPDATE companies SET
            top_naics = COALESCE((SELECT naics || ' ' || descr FROM company_naics n WHERE n.id = companies.id
                                  ORDER BY amount DESC LIMIT 1), ''),
            top_agency = COALESCE((SELECT agency FROM company_agencies a WHERE a.id = companies.id
                                   ORDER BY amount DESC LIMIT 1), '')""")
    con.executescript("DROP TABLE IF EXISTS temp.ufy; DROP TABLE IF EXISTS temp.rt;")
    db.set_meta(con, "latest_fy", latest_fy)
    db.set_meta(con, "active3_v", "1")
    log.info("rebuilt %d companies", n)
    return n


def _flush(con, companies, locs):
    n = len(companies)
    con.executemany(f"INSERT INTO companies ({','.join(COMPANY_COLS)}) VALUES ({','.join('?' * len(COMPANY_COLS))})",
                    ([c[k] for k in COMPANY_COLS] for c in companies))
    con.executemany("INSERT INTO company_locations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", locs)
    companies.clear()
    locs.clear()
    return n


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    rebuild(db.connect())
