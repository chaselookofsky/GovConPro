"""SAM.gov entity lookups: website, registration details and named points of contact.

SAM.gov personal API keys are rate limited (10 requests/day without a SAM.gov role,
1,000/day with one). Each request can look up 10 UEIs at once, so we batch, cache
results forever-ish (refreshed after 90 days) and stop at the daily budget.
"""
import json
import logging
import os
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from . import config

log = logging.getLogger("sam")
DAILY_LIMIT = int(os.environ.get("SAM_DAILY_LIMIT", "10"))
BATCH = 10
STALE_DAYS = 90


def requests_left(con) -> int:
    row = con.execute("SELECT requests FROM sam_usage WHERE day=?", (date.today().isoformat(),)).fetchone()
    return max(0, DAILY_LIMIT - (row[0] if row else 0))


def _count_request(con):
    con.execute("INSERT INTO sam_usage VALUES (?, 1) ON CONFLICT(day) DO UPDATE SET requests=requests+1",
                (date.today().isoformat(),))
    con.commit()


def _pick(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _addr(a):
    if not a:
        return ""
    parts = [a.get("addressLine1"), a.get("addressLine2"), a.get("city"),
             " ".join(x for x in (a.get("stateOrProvinceCode"), (a.get("zipCode") or "")) if x)]
    return ", ".join(p for p in parts if p)


def summarize(e: dict) -> dict:
    """Keep the fields a banker cares about."""
    reg = e.get("entityRegistration") or {}
    core = e.get("coreData") or {}
    info = core.get("entityInformation") or {}
    pocs = []
    for key, label in (("governmentBusinessPOC", "Government business"), ("electronicBusinessPOC", "Electronic business"),
                       ("pastPerformancePOC", "Past performance"), ("governmentBusinessAlternatePOC", "Government business (alt)"),
                       ("electronicBusinessAlternatePOC", "Electronic business (alt)")):
        p = _pick(e, "pointsOfContact", key)
        if p and (p.get("firstName") or p.get("lastName")):
            pocs.append({"role": label, "name": " ".join(x for x in (p.get("firstName"), p.get("middleInitial"), p.get("lastName")) if x).title(),
                         "title": p.get("title") or "", "address": _addr(p)})
    naics = [n.get("naicsCode") for n in (_pick(e, "assertions", "goodsAndServices", "naicsList") or []) if n.get("naicsCode")]
    btypes = [b.get("businessTypeDesc") for b in (_pick(core, "businessTypes", "businessTypeList") or []) if b.get("businessTypeDesc")]
    sba = [b.get("sbaBusinessTypeDesc") for b in (_pick(core, "businessTypes", "sbaBusinessTypeList") or []) if b.get("sbaBusinessTypeDesc")]
    return {
        "legal_name": reg.get("legalBusinessName"), "dba": reg.get("dbaName"), "cage": reg.get("cageCode"),
        "status": reg.get("registrationStatus"), "expires": reg.get("registrationExpirationDate"),
        "website": info.get("entityURL"), "start_date": info.get("entityStartDate"),
        "incorporated": _pick(core, "generalInformation", "stateOfIncorporationCode"),
        "structure": _pick(core, "generalInformation", "entityStructureDesc"),
        "physical_address": _addr(core.get("physicalAddress")), "mailing_address": _addr(core.get("mailingAddress")),
        "parent": _pick(core, "entityHierarchyInformation", "ultimateParentEntity", "legalBusinessName"),
        "business_types": btypes, "sba_types": sba, "naics": naics[:20], "points_of_contact": pocs,
    }


def fetch_batch(con, ueis: list[str]) -> int:
    ueis = [u for u in ueis if u and not u.startswith(("DUNS:", "NAME:"))][:BATCH]
    if not ueis or not config.SAM_API_KEY or requests_left(con) <= 0:
        return 0
    q = urllib.parse.urlencode({"api_key": config.SAM_API_KEY, "ueiSAM": "[" + "~".join(ueis) + "]",
                                "includeSections": "entityRegistration,coreData,assertions,pointsOfContact",
                                "samRegistered": "Yes"}, safe="[]~,")
    _count_request(con)
    try:
        with urllib.request.urlopen(f"{config.SAM_API}?{q}", timeout=60) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        log.warning("SAM.gov HTTP %s: %s", e.code, e.read()[:300])
        if e.code == 429:  # out of quota: mark today's budget used up
            con.execute("UPDATE sam_usage SET requests=? WHERE day=?", (DAILY_LIMIT, date.today().isoformat()))
            con.commit()
        return 0
    found = {}
    for ent in data.get("entityData") or []:
        uei = _pick(ent, "entityRegistration", "ueiSAM")
        if uei:
            found[uei] = summarize(ent)
    now = datetime.now(timezone.utc).isoformat()
    with con:
        for u in ueis:
            con.execute("INSERT OR REPLACE INTO sam_entities VALUES (?,?,?,?)",
                        (u, now, int(u in found), json.dumps(found.get(u) or {})))
    return len(found)


def queue(con, limit=BATCH, exclude=()):
    """Best next UEIs to look up: target-size companies with the most recent federal revenue."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=STALE_DAYS)).isoformat()
    rows = con.execute(
        """SELECT c.hq_uei FROM companies c LEFT JOIN sam_entities s ON s.uei = c.hq_uei
           WHERE (s.uei IS NULL OR s.fetched_at < ?) AND c.size_band != '$2B+' AND COALESCE(c.active3, 1) = 1
             AND c.hq_uei NOT LIKE 'DUNS:%' AND c.hq_uei NOT LIKE 'NAME:%'
           ORDER BY c.rev_latest DESC LIMIT ?""", (cutoff, limit + len(exclude))).fetchall()
    return [r[0] for r in rows if r[0] not in exclude][:limit]


def lookup_now(con, uei: str):
    """On-demand lookup for one company; fills the rest of the batch from the queue."""
    if not uei or requests_left(con) <= 0 or not config.SAM_API_KEY:
        return
    fetch_batch(con, [uei] + queue(con, BATCH - 1, exclude=(uei,)))


def enrich(con, max_requests=None):
    """Spend (most of) today's budget on the queue. Keeps 2 requests for on-demand lookups."""
    if not config.SAM_API_KEY:
        log.info("SAM_API_KEY not set; skipping SAM.gov enrichment")
        return 0
    n = 0
    budget = max_requests if max_requests is not None else max(0, requests_left(con) - 2)
    for _ in range(budget):
        q = queue(con)
        if not q:
            break
        n += fetch_batch(con, q)
    log.info("SAM.gov: %d entities found", n)
    return n


def get(con, uei: str):
    row = con.execute("SELECT * FROM sam_entities WHERE uei=?", (uei,)).fetchone()
    if not row:
        return None
    return {"fetched_at": row["fetched_at"], "found": bool(row["found"]), **json.loads(row["data"] or "{}")}
