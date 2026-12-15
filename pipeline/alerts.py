"""Contract-update alerts for companies assigned to a banker.

Once a day (and on demand) this asks USAspending what changed for each assigned company:
  * prime contract actions (new awards, modifications, de-obligations), found by the date the record
    was last changed, so Defense Department actions that USAspending publishes ~90 days late still
    show up the day they appear;
  * subcontracts reported to the company, by subaward date.
Each new item becomes one row in `alerts`; bankers mark them read in the app.

Runs as its own process (python -m pipeline.alerts) so it never adds to the web server's memory.
"""
import json
import logging
import re
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

from . import config, db

log = logging.getLogger("alerts")
FIRST_LOOKBACK_DAYS = 14   # when a company is first assigned, show what changed in the last two weeks
OVERLAP_DAYS = 3           # re-ask a few days back each time: USAspending posts some records late
SUB_LOOKBACK_DAYS = 60     # subawards are searched by their own date, which is often reported late
KEEP_DAYS = 400
PAGE = 100
MAX_PAGES = 10
_UEI = re.compile(r"^[A-Z0-9]{12}$")


def _post(path, body, tries=3):
    req = urllib.request.Request(f"{config.USASPENDING_API}{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except Exception as e:
            if attempt == tries - 1:
                raise
            log.warning("USAspending %s: %s; retrying", path, e)
            time.sleep(5 * (attempt + 1))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def watched(con):
    """Companies with an account owner (anything but archived)."""
    return [r[0] for r in con.execute(
        "SELECT company_id FROM relationships WHERE owner_id IS NOT NULL AND status != 'archive'")]


def _search_terms(con, cid):
    """The parent UEI plus its locations' UEIs. USAspending matches a parent UEI to all its subsidiaries."""
    ueis = [cid] + [r[0] for r in con.execute(
        "SELECT uei FROM company_locations WHERE id=? ORDER BY prime+sub DESC LIMIT 25", (cid,))]
    out = []
    for u in ueis:
        if _UEI.match(u or "") and u not in out:
            out.append(u)
    return out


PRIME_FIELDS = ["Award ID", "Mod", "Recipient Name", "Recipient UEI", "Action Date", "Transaction Amount",
                "Awarding Agency", "Transaction Description", "generated_internal_id"]
SUB_FIELDS = ["Sub-Award ID", "Sub-Award Amount", "Sub-Award Date", "Sub-Awardee Name", "Prime Recipient Name",
              "Awarding Agency", "Sub-Award Description", "Prime Award ID", "prime_award_generated_internal_id"]


def _prime_actions(terms, start, end):
    filters = {"award_type_codes": ["A", "B", "C", "D"], "recipient_search_text": terms,
               "time_period": [{"start_date": start, "end_date": end, "date_type": "last_modified_date"}]}
    for page in range(1, MAX_PAGES + 1):
        d = _post("/search/spending_by_transaction/", {"filters": filters, "fields": PRIME_FIELDS, "limit": PAGE,
                                                      "page": page, "sort": "Action Date", "order": "desc"})
        yield from d.get("results") or []
        if not (d.get("page_metadata") or {}).get("hasNext"):
            break


def _subawards(terms, start, end):
    filters = {"award_type_codes": ["A", "B", "C", "D"], "recipient_search_text": terms,
               "time_period": [{"start_date": start, "end_date": end}]}
    for page in range(1, MAX_PAGES + 1):
        d = _post("/search/spending_by_award/", {"filters": filters, "subawards": True, "fields": SUB_FIELDS,
                                                 "limit": PAGE, "page": page, "sort": "Sub-Award Date", "order": "desc"})
        yield from d.get("results") or []
        if not (d.get("page_metadata") or {}).get("hasNext"):
            break


def kind_of(mod, amount):
    if amount is not None and amount < 0:
        return "deobligation"
    if (mod or "0").strip() in ("", "0", "00", "000", "0000", "P00000"):
        return "new award"
    return "modification"


def check_company(con, cid, today=None):
    today = today or date.today()
    w = con.execute("SELECT since, checked_at FROM alert_watch WHERE company_id=?", (cid,)).fetchone()
    if w and w["checked_at"]:
        start = datetime.fromisoformat(w["checked_at"]).date() - timedelta(days=OVERLAP_DAYS)
        since = w["since"]
    else:
        start = today - timedelta(days=FIRST_LOOKBACK_DAYS)
        since = start.isoformat()
        con.execute("INSERT OR REPLACE INTO alert_watch (company_id, since) VALUES (?, ?)", (cid, since))
    terms = _search_terms(con, cid)
    if not terms:
        return 0
    found = _now()
    rows = []
    for r in _prime_actions(terms, start.isoformat(), today.isoformat()):
        amt = r.get("Transaction Amount")
        key = f"P:{r.get('generated_internal_id')}:{r.get('Mod') or '0'}"
        rows.append((cid, kind_of(r.get("Mod"), amt), key, r.get("Award ID"), r.get("Mod"), r.get("Action Date"), amt,
                     r.get("Awarding Agency"), r.get("Transaction Description"), r.get("Recipient Name"), None,
                     r.get("generated_internal_id"), found))
    sub_start = max(start - timedelta(days=SUB_LOOKBACK_DAYS), date(2007, 10, 1))
    for r in _subawards(terms, sub_start.isoformat(), today.isoformat()):
        if (r.get("Sub-Award Date") or "") < since:
            continue  # only subcontracts dated after the company was first watched
        amt = r.get("Sub-Award Amount")
        key = f"S:{r.get('Sub-Award ID')}:{r.get('prime_award_generated_internal_id')}:{r.get('Sub-Award Date')}:{amt}"
        rows.append((cid, "subcontract", key, r.get("Prime Award ID"), None, r.get("Sub-Award Date"), amt,
                     r.get("Awarding Agency"), r.get("Sub-Award Description"), r.get("Sub-Awardee Name"),
                     r.get("Prime Recipient Name"), r.get("prime_award_generated_internal_id"), found))
    before = con.total_changes
    con.executemany("""INSERT OR IGNORE INTO alerts (company_id, kind, ukey, award_id, mod, action_date, amount, agency,
                       description, recipient_name, prime_name, award_key, found_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    new = con.total_changes - before
    con.execute("UPDATE alert_watch SET checked_at=? WHERE company_id=?", (found, cid))
    con.commit()
    return new


def check_all(con, only=None):
    ids = [only] if only else watched(con)
    new = fails = 0
    for cid in ids:
        try:
            new += check_company(con, cid)
        except Exception as e:  # one bad company shouldn't stop the rest
            fails += 1
            log.warning("alerts for %s failed: %s", cid, e)
        time.sleep(0.3)  # be polite to USAspending
    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat()
    con.execute("DELETE FROM alert_reads WHERE alert_id IN (SELECT id FROM alerts WHERE found_at < ?)", (cutoff,))
    con.execute("DELETE FROM alerts WHERE found_at < ?", (cutoff,))
    con.commit()
    db.set_meta(con, "alerts_checked", json.dumps({"at": _now(), "companies": len(ids), "new": new, "failed": fails}))
    log.info("alerts: %d companies checked, %d new, %d failed", len(ids), new, fails)
    return new


# ---------- running it from the web server ----------
_child = None


def running() -> bool:
    return _child is not None and _child.poll() is None


def start_background(only=None) -> bool:
    """Run a check in its own process unless one is already going."""
    import subprocess
    import sys
    from pathlib import Path

    global _child
    if running():
        return False
    args = [sys.executable, "-m", "pipeline.alerts"] + ([only] if only else [])
    _child = subprocess.Popen(args, cwd=Path(__file__).resolve().parent.parent)
    return True


def last_check(con):
    try:
        return json.loads(db.get_meta(con, "alerts_checked") or "null")
    except ValueError:
        return None


# ---------- reading them back (used by the API) ----------
def for_banker(con, banker_id, min_amount=0, unread_only=False, limit=200):
    rows = con.execute(
        f"""SELECT a.*, c.name company_name, (rd.alert_id IS NOT NULL) is_read
            FROM alerts a JOIN relationships r ON r.company_id = a.company_id AND r.owner_id = ? AND r.status != 'archive'
            LEFT JOIN companies c ON c.id = a.company_id
            LEFT JOIN alert_reads rd ON rd.alert_id = a.id AND rd.banker_id = ?
            WHERE ABS(COALESCE(a.amount, 0)) >= ? {"AND rd.alert_id IS NULL" if unread_only else ""}
            ORDER BY a.found_at DESC, a.action_date DESC, a.id DESC LIMIT ?""",
        (banker_id, banker_id, float(min_amount or 0), limit)).fetchall()
    return [dict(r) for r in rows]


def unread_count(con, banker_id, min_amount=0):
    return con.execute(
        """SELECT COUNT(*) FROM alerts a JOIN relationships r ON r.company_id = a.company_id AND r.owner_id = ?
                                           AND r.status != 'archive'
           WHERE ABS(COALESCE(a.amount, 0)) >= ?
             AND NOT EXISTS (SELECT 1 FROM alert_reads rd WHERE rd.alert_id = a.id AND rd.banker_id = ?)""",
        (banker_id, float(min_amount or 0), banker_id)).fetchone()[0]


def for_company(con, cid, limit=25):
    return [dict(r) for r in con.execute(
        "SELECT * FROM alerts WHERE company_id=? ORDER BY action_date DESC, id DESC LIMIT ?", (cid, limit))]


def mark_read(con, banker_id, ids=None, min_amount=0):
    """Mark the given alerts read, or all of the banker's alerts when ids is None."""
    if ids is None:
        ids = [a["id"] for a in for_banker(con, banker_id, min_amount=min_amount, unread_only=True, limit=100000)]
    con.executemany("INSERT OR IGNORE INTO alert_reads (banker_id, alert_id) VALUES (?, ?)", [(banker_id, int(i)) for i in ids])
    con.commit()
    return len(ids)


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    c = db.connect()
    check_all(c, only=sys.argv[1] if len(sys.argv) > 1 else None)
