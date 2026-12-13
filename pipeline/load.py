"""Load one downloaded zip (prime transactions + subawards) into per-file aggregates.

Rows are streamed, never held in memory, so this runs fine on a 512 MB server.
"""
import csv
import io
import logging
import re
import sys
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import config, db

log = logging.getLogger("load")
csv.field_size_limit(sys.maxsize)

_SUFFIX = re.compile(r"[,.]?\s+(INCORPORATED|INC|LLC|L\.L\.C|CORPORATION|CORP|CO|COMPANY|LTD|LP|LLP|PLLC|PC)\.?$")


def norm_name(name: str) -> str:
    n = re.sub(r"\s+", " ", (name or "").upper()).strip(" .,")
    for _ in range(2):
        n = _SUFFIX.sub("", n).strip(" .,")
    return n


def entity_key(uei, duns, name) -> str:
    uei = (uei or "").strip().upper()
    if uei:
        return uei
    duns = (duns or "").strip()
    if duns:
        return f"DUNS:{duns}"
    n = norm_name(name)
    return f"NAME:{n}" if n else ""


def _flag(v) -> int:
    return 1 if (v or "").strip().lower() in ("t", "true", "y", "yes", "1") else 0


def _num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


_NOT_A_NAME = re.compile(r"^(N/?A|NONE|NULL|NOT APPLICABLE|UNKNOWN|-+|\.+)(\s+(N/?A|NONE))*$", re.I)


def _real_name(nm: str) -> bool:
    return len(nm) > 2 and not _NOT_A_NAME.match(" ".join(nm.split()))


_DBA_JUNK = re.compile(r"^(N/?A|NONE|NULL|SAME|SAME AS ABOVE|-+|\.+)$", re.I)


def _dba(v, legal) -> str:
    """A 'doing business as' name worth showing: not blank, not a placeholder, not just the legal name again."""
    v = " ".join((v or "").split())
    if not v or _DBA_JUNK.match(v):
        return ""
    norm = lambda s: re.sub(r"[^A-Z0-9]", "", (s or "").upper())
    return "" if norm(v) == norm(legal) else v


def _zip5(v) -> str:
    v = re.sub(r"\D", "", v or "")
    return v[:5] if len(v) >= 5 else ""


def _fy(date_str: str, fallback: int) -> int:
    try:
        d = datetime.strptime(date_str[:10], "%Y-%m-%d")
        return d.year + 1 if d.month >= 10 else d.year
    except (TypeError, ValueError):
        return fallback


def _open_csvs(zpath: Path):
    z = zipfile.ZipFile(zpath)
    for info in z.infolist():
        if info.filename.lower().endswith(".csv"):
            kind = "sub" if "Subaward" in info.filename else "prime"
            yield kind, csv.DictReader(io.TextIOWrapper(z.open(info), encoding="utf-8", errors="replace", newline=""))


class _Info:
    """Keeps the newest details seen for each recipient in this file."""

    def __init__(self):
        self.rows = {}

    def offer(self, key, date, row):
        cur = self.rows.get(key)
        if cur is None or (date or "") >= (cur["last_date"] or ""):
            if cur:  # keep flags sticky within the file
                for f in ("small", "woman", "veteran", "sdvosb", "c8a", "hubzone", "minority"):
                    row[f] = max(row[f], cur[f]) if f != "small" else row[f]
                row["dba"] = row.get("dba") or cur.get("dba") or ""
            self.rows[key] = row


def load_zip(con, zpath: Path, state: str, fy: int):
    src = zpath.name
    prime = defaultdict(lambda: [0.0, 0])  # (uei, fy) -> amount, actions
    sub = defaultdict(lambda: [0.0, 0])
    naics = defaultdict(float)  # (uei, naics) -> amount
    naics_desc = {}
    agency = defaultdict(float)
    subprime = defaultdict(float)
    info = _Info()
    officers = {}
    n_prime = n_sub = n_sub_skipped = 0
    seen_sub = set()

    for kind, reader in _open_csvs(zpath):
        if kind == "prime":
            for r in reader:
                n_prime += 1
                key = entity_key(r["recipient_uei"], r["recipient_duns"], r["recipient_name"])
                if not key:
                    continue
                amt = _num(r["federal_action_obligation"])
                rfy = int(r["action_date_fiscal_year"] or fy)
                p = prime[(key, rfy)]
                p[0] += amt
                p[1] += 1
                if r["naics_code"]:
                    naics[(key, r["naics_code"])] += amt
                    naics_desc[r["naics_code"]] = r["naics_description"]
                if r["awarding_agency_name"]:
                    agency[(key, r["awarding_agency_name"])] += amt
                date = r["action_date"]
                pkey = entity_key(r["recipient_parent_uei"], r["recipient_parent_duns"], "") or key
                info.offer(key, date, {
                    "uei": key, "name": r["recipient_name"], "parent_uei": pkey,
                    "parent_name": r["recipient_parent_name"] or r["recipient_name"],
                    "address": " ".join(x for x in (r["recipient_address_line_1"], r["recipient_address_line_2"]) if x),
                    "city": r["recipient_city_name"], "state": r["recipient_state_code"],
                    "zip": _zip5(r["recipient_zip_4_code"]), "county": r["recipient_county_name"],
                    "phone": r["recipient_phone_number"], "last_date": date,
                    "dba": _dba(r.get("recipient_doing_business_as_name"), r["recipient_name"]),
                    "small": 1 if r["contracting_officers_determination_of_business_size_code"] == "S" else 0,
                    "woman": _flag(r["woman_owned_business"]) or _flag(r["women_owned_small_business"]),
                    "veteran": _flag(r["veteran_owned_business"]),
                    "sdvosb": _flag(r["service_disabled_veteran_owned_business"]),
                    "c8a": _flag(r["c8a_program_participant"]) or _flag(r["sba_certified_8a_joint_venture"]),
                    "hubzone": _flag(r["historically_underutilized_business_zone_hubzone_firm"]),
                    "minority": _flag(r["minority_owned_business"]),
                })
                for i in range(1, 6):
                    nm = (r.get(f"highly_compensated_officer_{i}_name") or "").strip()
                    if _real_name(nm):
                        k = (key, " ".join(nm.split()).title())
                        if date > officers.get(k, ""):
                            officers[k] = date
        else:
            for r in reader:
                n_sub += 1
                key = entity_key(r["subawardee_uei"], r["subawardee_duns"], r["subawardee_name"])
                if not key:
                    continue
                amt = _num(r["subaward_amount"])
                prime_amt = _num(r["prime_award_amount"])
                # Primes self-report subawards: drop obvious errors (a sub bigger than its prime award)
                # and the same subaward reported more than once.
                dedup = (r["prime_award_unique_key"], r["subaward_number"], key, r["subaward_action_date"], amt)
                if (prime_amt > 0 and amt > prime_amt) or dedup in seen_sub:
                    n_sub_skipped += 1
                    continue
                seen_sub.add(dedup)
                sfy = int(r["subaward_action_date_fiscal_year"] or 0) or _fy(r["subaward_action_date"], fy)
                s = sub[(key, sfy)]
                s[0] += amt
                s[1] += 1
                prime_name = " ".join((r["prime_awardee_parent_name"] or r["prime_awardee_name"] or "").upper().split()).rstrip(".")
                if prime_name:
                    subprime[(key, prime_name)] += amt
                date = r["subaward_action_date"]
                types = (r["subawardee_business_types"] or "").upper()
                pkey = entity_key(r["subawardee_parent_uei"], r["subawardee_parent_duns"], "") or key
                cur = info.rows.get(key)
                # Prime records are the better source of details; only use sub details for sub-only firms
                if cur is None or cur.get("_from_sub"):
                    row = {
                        "uei": key, "name": r["subawardee_name"], "parent_uei": pkey,
                        "parent_name": r["subawardee_parent_name"] or r["subawardee_name"],
                        "address": r["subawardee_address_line_1"], "city": r["subawardee_city_name"],
                        "state": r["subawardee_state_code"], "zip": _zip5(r["subawardee_zip_code"]), "county": "",
                        "phone": "", "last_date": date, "small": 0,
                        "dba": _dba(r.get("subawardee_dba_name"), r["subawardee_name"]),
                        "woman": int("WOMAN-OWNED" in types or "WOMEN-OWNED" in types or "WOMAN OWNED" in types),
                        "veteran": int("VETERAN" in types),
                        "sdvosb": int("SERVICE DISABLED" in types or "SERVICE-DISABLED" in types),
                        "c8a": int("8(A)" in types or "8A " in types),
                        "hubzone": int("HUBZONE" in types),
                        "minority": int("MINORITY" in types),
                        "_from_sub": True,
                    }
                    info.offer(key, date, row)
                for i in range(1, 6):
                    nm = (r.get(f"subawardee_highly_compensated_officer_{i}_name") or "").strip()
                    if _real_name(nm):
                        k = (key, " ".join(nm.split()).title())
                        if date > officers.get(k, ""):
                            officers[k] = date

    with con:
        for t in ("agg_prime", "agg_sub", "agg_naics", "agg_agency", "agg_subprime"):
            con.execute(f"DELETE FROM {t} WHERE src=?", (src,))
        con.executemany("INSERT INTO agg_prime VALUES (?,?,?,?,?)", ((src, k, f, a, n) for (k, f), (a, n) in prime.items()))
        con.executemany("INSERT INTO agg_sub VALUES (?,?,?,?,?)", ((src, k, f, a, n) for (k, f), (a, n) in sub.items()))
        con.executemany("INSERT INTO agg_naics VALUES (?,?,?,?,?)",
                        ((src, k, c, naics_desc.get(c, ""), a) for (k, c), a in naics.items()))
        con.executemany("INSERT INTO agg_agency VALUES (?,?,?,?)", ((src, k, g, a) for (k, g), a in agency.items()))
        con.executemany("INSERT INTO agg_subprime VALUES (?,?,?,?)", ((src, k, p, a) for (k, p), a in subprime.items()))
        cols = ["uei", "name", "parent_uei", "parent_name", "address", "city", "state", "zip", "county", "phone",
                "last_date", "dba", "small", "woman", "veteran", "sdvosb", "c8a", "hubzone", "minority"]
        # A newer record without a DBA doesn't wipe out one we already have.
        upd = ", ".join(f"{c}=COALESCE(NULLIF(excluded.{c}, ''), recipients.{c})" if c == "dba" else f"{c}=excluded.{c}"
                        for c in cols[1:])
        con.executemany(
            f"INSERT INTO recipients ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
            f"ON CONFLICT(uei) DO UPDATE SET {upd} WHERE excluded.last_date >= COALESCE(recipients.last_date, '')",
            ([row[c] for c in cols] for row in info.rows.values()))
        con.executemany(
            "INSERT INTO officers VALUES (?,?,?) ON CONFLICT(uei, name) DO UPDATE SET last_date=MAX(last_date, excluded.last_date)",
            ((k, nm, d) for (k, nm), d in officers.items()))
        con.execute("INSERT OR REPLACE INTO loaded_files VALUES (?,?,?,?,?,?,?)",
                    (src, state, fy, _sig(zpath), n_prime, n_sub, datetime.now(timezone.utc).isoformat()))
    log.info("loaded %s: %d prime rows, %d sub rows (%d bad/duplicate subs skipped)", src, n_prime, n_sub, n_sub_skipped)
    return n_prime, n_sub


def _sig(z: Path) -> str:
    st = z.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


def load_pending(con, force=False, delete_after=False):
    """Load every zip in RAW_DIR that is new or changed since it was last loaded.

    With delete_after, each zip is removed once loaded to save disk space; the
    database remembers which files were loaded so they aren't downloaded again.
    """
    done = {r["src"]: r["zip_sig"] for r in con.execute("SELECT src, zip_sig FROM loaded_files")}
    n = 0
    for z in sorted(config.RAW_DIR.glob("*_FY*.zip")):
        m = re.match(r"([A-Z]{2})_FY(\d{4})\.zip", z.name)
        if not m:
            continue
        if not force and done.get(z.name) == _sig(z):
            continue
        load_zip(con, z, m.group(1), int(m.group(2)))
        n += 1
        if delete_after:
            z.unlink()
    return n


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    c = db.connect()
    print(load_pending(c, force="--force" in sys.argv), "files loaded")
