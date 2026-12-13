"""Roll recipients (individual UEIs) up to parent companies and build the tables the app reads."""
import logging
import re
from collections import defaultdict

import zipcodes

from . import config, db

log = logging.getLogger("rollup")

PLACEHOLDER = re.compile(r"MISCELLANEOUS|UNDISCLOSED|REDACTED DUE TO PII|MULTIPLE RECIPIENTS", re.I)
FLAGS = ("small", "woman", "veteran", "sdvosb", "c8a", "hubzone", "minority")

_zip_cache = {}


def geocode_zip(z):
    if not z:
        return None, None
    if z not in _zip_cache:
        try:
            m = zipcodes.matching(z)
            _zip_cache[z] = (float(m[0]["lat"]), float(m[0]["long"])) if m else (None, None)
        except Exception:
            _zip_cache[z] = (None, None)
    return _zip_cache[z]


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


def rebuild(con):
    latest_fy = config.current_fy() - 1  # most recent complete fiscal year
    rec = {r["uei"]: dict(r) for r in con.execute("SELECT * FROM recipients")}

    prime = defaultdict(lambda: defaultdict(float))
    sub = defaultdict(lambda: defaultdict(float))
    for r in con.execute("SELECT uei, fy, SUM(amount) a FROM agg_prime GROUP BY uei, fy"):
        prime[r["uei"]][r["fy"]] = r["a"]
    for r in con.execute("SELECT uei, fy, SUM(amount) a FROM agg_sub GROUP BY uei, fy"):
        sub[r["uei"]][r["fy"]] = r["a"]

    # Map every recipient to its company (its parent, or itself)
    members = defaultdict(list)
    for uei in set(prime) | set(sub):
        info = rec.get(uei)
        if not info or PLACEHOLDER.search(info["name"] or ""):
            continue
        cid = info["parent_uei"] or uei
        if PLACEHOLDER.search(info["parent_name"] or ""):
            cid = uei
        members[cid].append(uei)

    companies, cfy, locs = [], [], []
    company_of = {}
    for cid, uids in members.items():
        by_fy = defaultdict(lambda: [0.0, 0.0])
        loc_rows = []
        for u in uids:
            company_of[u] = cid
            p_tot = sum(prime[u].values())
            s_tot = sum(sub[u].values())
            for fy, a in prime[u].items():
                by_fy[fy][0] += a
            for fy, a in sub[u].items():
                by_fy[fy][1] += a
            loc_rows.append((u, p_tot, s_tot))
        if cid in rec:
            hq, inferred = cid, 0
        else:
            hq, inferred = max(loc_rows, key=lambda x: x[1] + x[2])[0], 1
        h = rec[hq]
        newest = max((rec[u] for u in uids), key=lambda r: r["last_date"] or "")
        name = newest["parent_name"] if cid not in rec else (rec[cid]["name"] or newest["parent_name"])
        dba = (h.get("dba") or "") if h.get("dba") and h["dba"].upper() != (name or "").upper() else ""
        lat, lon = geocode_zip(h["zip"])
        fys = sorted(fy for fy, v in by_fy.items() if v[0] or v[1])
        rev = lambda fy: sum(by_fy[fy]) if fy in by_fy else 0.0
        peak3 = max(rev(latest_fy), rev(latest_fy - 1), rev(latest_fy - 2))
        flags = {f: max(rec[u][f] or 0 for u in uids) for f in FLAGS}
        flags["small"] = h["small"] or 0
        companies.append({
            "id": cid, "name": name, "dba": dba, "hq_uei": hq, "hq_inferred": inferred,
            "address": h["address"], "city": h["city"], "state": h["state"], "zip": h["zip"], "county": h["county"],
            "lat": lat, "lon": lon,
            "total_prime": sum(v[0] for v in by_fy.values()), "total_sub": sum(v[1] for v in by_fy.values()),
            "latest_fy": latest_fy, "rev_latest": rev(latest_fy),
            "prime_latest": by_fy[latest_fy][0] if latest_fy in by_fy else 0.0,
            "sub_latest": by_fy[latest_fy][1] if latest_fy in by_fy else 0.0,
            "rev_prior": rev(latest_fy - 1), "rev_peak": max((sum(v) for v in by_fy.values()), default=0.0),
            "first_fy": fys[0] if fys else None, "last_fy": fys[-1] if fys else None, "n_locations": len(uids),
            **flags, "top_naics": "", "top_agency": "", "size_band": size_band(peak3),
        })
        for fy, (p, s) in by_fy.items():
            cfy.append((cid, fy, p, s))
        for u, p, s in loc_rows:
            r = rec[u]
            la, lo = geocode_zip(r["zip"])
            locs.append((cid, u, r["name"], r["address"], r["city"], r["state"], r["zip"], la, lo, p, s, int(u == hq)))

    def top_by_company(sql, cols):
        agg = defaultdict(float)
        for row in con.execute(sql):
            cid = company_of.get(row[0])
            if cid:
                agg[(cid,) + tuple(row[1:cols])] += row[cols]
        return agg

    naics = top_by_company("SELECT uei, naics, MAX(descr), SUM(amount) FROM agg_naics GROUP BY uei, naics", 3)
    agencies = top_by_company("SELECT uei, agency, SUM(amount) FROM agg_agency GROUP BY uei, agency", 2)
    primes = top_by_company("SELECT uei, prime_name, SUM(amount) FROM agg_subprime GROUP BY uei, prime_name", 2)

    def keep_top(agg, n):
        per = defaultdict(list)
        for k, a in agg.items():
            per[k[0]].append(k[1:] + (a,))
        out = []
        for cid, rows in per.items():
            rows.sort(key=lambda x: -x[-1])
            out += [(cid,) + r for r in rows[:n] if r[-1] > 0]
        return out

    naics_rows = keep_top(naics, 8)
    agency_rows = keep_top(agencies, 8)
    prime_rows = keep_top(primes, 8)
    top_n = {r[0]: f"{r[1]} {r[2]}" for r in reversed(naics_rows)}
    top_a = {r[0]: r[1] for r in reversed(agency_rows)}
    for c in companies:
        c["top_naics"] = top_n.get(c["id"], "")
        c["top_agency"] = top_a.get(c["id"], "")

    with con:
        for t in ("companies", "company_fy", "company_locations", "company_naics", "company_agencies", "company_primes"):
            con.execute(f"DELETE FROM {t}")
        cols = list(companies[0].keys()) if companies else []
        con.executemany(f"INSERT INTO companies ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                        ([c[k] for k in cols] for c in companies))
        con.executemany("INSERT INTO company_fy VALUES (?,?,?,?)", cfy)
        con.executemany("INSERT INTO company_locations VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", locs)
        con.executemany("INSERT INTO company_naics VALUES (?,?,?,?)", naics_rows)
        con.executemany("INSERT INTO company_agencies VALUES (?,?,?)", agency_rows)
        con.executemany("INSERT INTO company_primes VALUES (?,?,?)", prime_rows)
    db.set_meta(con, "latest_fy", latest_fy)
    log.info("rebuilt %d companies from %d recipients", len(companies), len(company_of))
    return len(companies)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    rebuild(db.connect())
