"""GovConPro web server: JSON API + the single-page app."""
import csv
import hashlib
import hmac
import io
import json
import math
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import crm
from pipeline import alerts, download, config, db, run, sam

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("server")
STATIC = Path(__file__).parent / "static"
ACCESS_CODE = os.environ.get("APP_ACCESS_CODE", "")
COOKIE = "gcp_access"
AUTO_REFRESH = os.environ.get("GOVCON_AUTO_REFRESH", "1") == "1"
ALERT_HOUR_UTC = int(os.environ.get("GOVCON_ALERT_HOUR_UTC", "11"))
REFRESH_DAYS = int(os.environ.get("GOVCON_REFRESH_DAYS", "7"))
# Basemap. OpenStreetMap's own tiles need no key and suit a small team. For heavier use, set MAP_TILE_URL to a
# keyed provider (e.g. MapTiler or Stadia) and MAP_TILE_ATTRIBUTION to its credit line.
TILE_URL = os.environ.get("MAP_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
TILE_ATTR = os.environ.get("MAP_TILE_ATTRIBUTION",
                           '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors')

@asynccontextmanager
async def lifespan(_app):
    db.connect().close()
    run.clear_stale()
    if AUTO_REFRESH:
        threading.Thread(target=_scheduler, daemon=True).start()
    yield


app = FastAPI(title="GovConPro", docs_url=None, redoc_url=None, lifespan=lifespan)
_local = threading.local()


def con():
    c = getattr(_local, "con", None)
    if c is None:
        c = _local.con = db.connect()
    return c


def _token():
    return hmac.new(ACCESS_CODE.encode(), b"govconpro", hashlib.sha256).hexdigest()


def _authed(req: Request) -> bool:
    return not ACCESS_CODE or hmac.compare_digest(req.cookies.get(COOKIE, ""), _token())


@app.middleware("http")
async def gate(req: Request, call_next):
    p = req.url.path
    open_paths = ("/api/login", "/api/health", "/login.html", "/static/styles.css", "/static/icon.svg", "/manifest.webmanifest")
    if not _authed(req) and not p.startswith(open_paths):
        if p.startswith("/api/"):
            return JSONResponse({"error": "access code required"}, status_code=401)
        return FileResponse(STATIC / "login.html", headers={"Cache-Control": "no-store"})
    resp = await call_next(req)
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"  # map tile servers need a referrer
    if p == "/" or p.startswith("/api/") or p.endswith(".js"):
        resp.headers["Cache-Control"] = "no-cache"  # always pick up new deploys and fresh data
    return resp


@app.post("/api/login")
async def login(req: Request):
    body = await req.json()
    if not ACCESS_CODE or hmac.compare_digest(str(body.get("code", "")), ACCESS_CODE):
        r = JSONResponse({"ok": True})
        r.set_cookie(COOKIE, _token() if ACCESS_CODE else "", max_age=180 * 86400, httponly=True, samesite="lax",
                     secure=req.url.scheme == "https")
        return r
    time.sleep(1)
    raise HTTPException(401, "Wrong access code")


@app.get("/api/health")
def health():
    n = con().execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    return {"ok": True, "companies": n, "refresh": run.current_status(con())["stage"]}


@app.get("/api/meta")
def meta():
    c = con()
    files = c.execute("SELECT state, MIN(fy) a, MAX(fy) b, COUNT(*) n FROM loaded_files GROUP BY state").fetchall()
    return {
        "states": config.STATES,
        "loaded": {r["state"]: {"first_fy": r["a"], "last_fy": r["b"], "files": r["n"]} for r in files},
        "latest_fy": int(db.get_meta(c, "latest_fy", config.current_fy() - 1)),
        # Dashboard totals count companies that aren't archived (by a banker or automatically for having
        # no federal dollars in the last 3 fiscal years); archived ones are reported separately.
        "companies": c.execute(f"SELECT COUNT(*) FROM {FROM} WHERE {STATUS_SQL} <> 'archive'").fetchone()[0],
        "archived": c.execute(f"SELECT COUNT(*) FROM {FROM} WHERE {STATUS_SQL} = 'archive'").fetchone()[0],
        "archived_auto": c.execute("SELECT COUNT(*) FROM companies LEFT JOIN relationships r ON r.company_id = companies.id "
                                   "WHERE r.status IS NULL AND companies.active3 = 0").fetchone()[0],
        "active_since_fy": int(db.get_meta(c, "latest_fy", config.current_fy() - 1)) - 2,
        # Organizations by HQ state (not archived), and how many fiscal-year files each state needs when fully loaded.
        "by_state": {r[0] or "": r[1] for r in c.execute(
            f"SELECT state, COUNT(*) FROM {FROM} WHERE {STATUS_SQL} <> 'archive' GROUP BY state")},
        "first_fy": config.FIRST_FY, "current_fy": config.current_fy(),
        "files_per_state": config.current_fy() - config.FIRST_FY + 1,
        "last_refresh": db.get_meta(c, "last_refresh"),
        "refresh": run.current_status(c),
        "statuses": [{"key": k, "label": v, "note_required": k in crm.NOTE_REQUIRED,
                      "owner_required": k in crm.OWNER_REQUIRED} for k, v in crm.STATUSES.items()],
        "tiles": {"url": TILE_URL, "attribution": TILE_ATTR},
        "sam": {"configured": bool(config.SAM_API_KEY), "requests_left_today": sam.requests_left(c),
                "cached": c.execute("SELECT COUNT(*) FROM sam_entities WHERE found=1").fetchone()[0]},
    }


SORTS = {"rev_latest": "rev_latest", "rev_prior": "rev_prior", "rev_peak": "rev_peak", "total": "(total_prime+total_sub)",
         "sub_latest": "sub_latest", "name": "name", "growth": "(rev_latest - rev_prior)", "locations": "n_locations",
         "updated": "r.updated_at"}
FLAG_COLS = {"small", "woman", "veteran", "sdvosb", "c8a", "hubzone", "minority"}
BANDS = ["Under $1M", "$1-10M", "$10-50M", "$50-250M", "$250M-2B", "$2B+"]
FROM = "companies LEFT JOIN relationships r ON r.company_id = companies.id"
# A company nobody has designated is UQP, or Archive if it had no federal dollars in the last 3 fiscal years
# (companies.active3 = 0). That auto-archive lifts by itself if the company wins new work, and any designation
# a banker sets (even UQP) overrides it.
STATUS_SQL = (f"COALESCE(r.status, CASE WHEN COALESCE(companies.active3, 1) = 1 THEN '{crm.DEFAULT_STATUS}' "
              f"ELSE 'archive' END)")
MILES_PER_DEG = 69.05


def _me(req: Request):
    """The banker using the app, from the X-Banker header the app sends (chosen on the device)."""
    return crm.banker(con(), req.headers.get("x-banker"))


def _near(q: dict):
    """Distance from the banker's location: (squared-distance SQL, args) or None.
    Uses a flat-earth approximation, which is accurate to well under 1% at these distances."""
    try:
        lat, lon = (float(x) for x in q["near"].split(","))
    except (KeyError, ValueError, AttributeError):
        return None
    k = math.cos(math.radians(lat))
    return "((lat - ?) * (lat - ?) + (lon - ?) * (lon - ?) * ?)", [lat, lat, lon, lon, k * k], (lat, lon, k)


def _where(q: dict, me=None):
    w, args = [], []
    if q.get("q"):
        w.append("(name LIKE ? OR city LIKE ? OR top_naics LIKE ? OR companies.id = ?)")
        s = f"%{q['q'].strip()}%"
        args += [s, s, s, q["q"].strip().upper()]
    states = [s for s in (q.get("states") or "").split(",") if s]
    if states:
        w.append(f"state IN ({','.join('?' * len(states))})")
        args += states
    bands = [b for b in (q.get("bands") or "").split("|") if b in BANDS]
    if bands:
        w.append(f"size_band IN ({','.join('?' * len(bands))})")
        args += bands
    for f in (q.get("flags") or "").split(","):
        if f in FLAG_COLS:
            w.append(f"{f} = 1")
    if q.get("active") == "1":
        w.append("last_fy >= ?")
        args.append(int(db.get_meta(con(), "latest_fy", config.current_fy() - 1)) - 1)
    if q.get("naics"):
        w.append("top_naics LIKE ?")
        args.append(q["naics"].strip() + "%")
    if q.get("min"):
        w.append("rev_latest >= ?")
        args.append(float(q["min"]))
    if q.get("max"):
        w.append("rev_latest <= ?")
        args.append(float(q["max"]))
    if q.get("bbox"):
        s, wl, n, e = (float(x) for x in q["bbox"].split(","))
        w.append("lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?")
        args += [s, n, wl, e]
    # HQ city (one or more, comma-separated) and ZIP code (one or more, each may be a prefix like 221).
    cities = [c.strip() for c in (q.get("city") or "").split(",") if c.strip()]
    if cities:
        w.append("(" + " OR ".join("city LIKE ?" for _ in cities) + ")")
        args += cities
    zips = [z.strip() for z in (q.get("zip") or "").split(",") if z.strip().isdigit()]
    if zips:
        w.append("(" + " OR ".join("zip LIKE ?" for _ in zips) + ")")
        args += [z + "%" for z in zips]
    # Relationship designation. A company nobody has designated counts as UQP.
    statuses = [s for s in (q.get("status") or "").split(",") if s in crm.STATUSES]
    if statuses:
        w.append(f"{STATUS_SQL} IN ({','.join('?' * len(statuses))})")
        args += statuses
    owner = q.get("owner")
    if owner == "me":
        w.append("r.owner_id = ?")
        args.append(me["id"] if me else -1)
    elif owner == "none":
        w.append("r.owner_id IS NULL")
    elif owner:
        w.append("r.owner_id = ?")
        args.append(int(owner))
    if q.get("list"):
        w.append("companies.id IN (SELECT company_id FROM list_items WHERE list_id = ?)")
        args.append(int(q["list"]))
    # Archived companies drop out of everyday views; ask for them by status, or open a list that has them.
    if not statuses and not q.get("list"):
        w.append(f"{STATUS_SQL} <> 'archive'")
    near = _near(q)
    if near and q.get("radius"):
        miles = float(q["radius"])
        w.append(f"lat IS NOT NULL AND {near[0]} <= ?")
        args += near[1] + [(miles / MILES_PER_DEG) ** 2]
    return ("WHERE " + " AND ".join(w)) if w else "", args


def _order(q: dict):
    """ORDER BY clause and its args. Nearest-first needs the banker's location."""
    direction = "ASC" if q.get("dir") == "asc" else "DESC"
    if q.get("sort") == "distance":
        near = _near(q)
        if near:
            return f"lat IS NULL, {near[0]} ASC, companies.id", near[1]
        q = {**q, "sort": "rev_latest"}
    order = SORTS.get(q.get("sort", "rev_latest"), "rev_latest")
    if q.get("sort") == "name":
        direction = "ASC" if q.get("dir") != "desc" else "DESC"
    return f"{order} {direction}, companies.id", []


def _miles(q: dict, lat, lon):
    near = _near(q)
    if not near or lat is None:
        return None
    a, b, k = near[2]
    return round(MILES_PER_DEG * math.sqrt((lat - a) ** 2 + ((lon - b) * k) ** 2), 1)


LIST_COLS = ("companies.id, name, city, state, zip, lat, lon, rev_latest, prime_latest, sub_latest, rev_prior, rev_peak, "
             "total_prime, total_sub, first_fy, last_fy, n_locations, size_band, top_naics, top_agency, hq_inferred, "
             "small, woman, veteran, sdvosb, c8a, hubzone, minority, " + STATUS_SQL + " status, r.owner_id, "
             "(SELECT name FROM bankers b WHERE b.id = r.owner_id) owner_name")


@app.get("/api/companies")
def companies(request: Request):
    q = dict(request.query_params)
    where, args = _where(q, _me(request))
    order, oargs = _order(q)
    limit = min(int(q.get("limit", 50)), 500)
    offset = int(q.get("offset", 0))
    c = con()
    if q.get("ids_only") == "1":  # for "save these results as a list"
        return [r[0] for r in c.execute(f"SELECT companies.id FROM {FROM} {where} ORDER BY {order} LIMIT 5000", args + oargs)]
    total = c.execute(f"SELECT COUNT(*), SUM(prime_latest), SUM(sub_latest) FROM {FROM} {where}", args).fetchone()
    rows = c.execute(f"SELECT {LIST_COLS} FROM {FROM} {where} ORDER BY {order} LIMIT ? OFFSET ?",
                     args + oargs + [limit, offset]).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["miles"] = _miles(q, d["lat"], d["lon"])
        out.append(d)
    return {"total": total[0], "area_prime_latest": total[1] or 0, "area_sub_latest": total[2] or 0, "rows": out}


MAP_LIMIT = int(os.environ.get("GOVCON_MAP_LIMIT", "6000"))


@app.get("/api/map")
def map_points(request: Request):
    q = dict(request.query_params)
    where, args = _where(q, _me(request))
    where = (where + " AND " if where else "WHERE ") + "lat IS NOT NULL"
    # The map asks only for the area on screen ("view" = south,west,north,east). If an area holds more
    # companies than a phone can draw smoothly, send the largest ones and say how many there are in all.
    if q.get("view"):
        try:
            s, w, n, e = (float(x) for x in q["view"].split(","))
            where += " AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?"
            args = args + [s, n, w, e]
        except ValueError:
            pass
    c = con()
    total = c.execute(f"SELECT COUNT(*) FROM {FROM} {where}", args).fetchone()[0]
    rows = c.execute(f"SELECT companies.id, name, lat, lon, rev_latest, size_band, {STATUS_SQL} status FROM {FROM} {where} "
                     f"ORDER BY rev_latest DESC LIMIT ?", args + [MAP_LIMIT]).fetchall()
    return {"total": total, "limit": MAP_LIMIT,
            "points": [[r["id"], r["name"], r["lat"], r["lon"], r["rev_latest"], r["size_band"], r["status"]] for r in rows]}


@app.get("/api/companies/{cid}")
def company(cid: str):
    c = con()
    row = c.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()
    if not row:
        raise HTTPException(404, "Not found")
    d = dict(row)
    d["years"] = [dict(r) for r in c.execute("SELECT fy, prime, sub FROM company_fy WHERE id=? ORDER BY fy", (cid,))]
    d["locations"] = [dict(r) for r in c.execute(
        "SELECT uei, name, address, city, state, zip, lat, lon, prime, sub, is_hq FROM company_locations WHERE id=? "
        "ORDER BY is_hq DESC, prime+sub DESC", (cid,))]
    d["naics"] = [dict(r) for r in c.execute("SELECT naics, descr, amount FROM company_naics WHERE id=? ORDER BY amount DESC", (cid,))]
    d["agencies"] = [dict(r) for r in c.execute("SELECT agency, amount FROM company_agencies WHERE id=? ORDER BY amount DESC", (cid,))]
    d["primes"] = [dict(r) for r in c.execute("SELECT prime_name, amount FROM company_primes WHERE id=? ORDER BY amount DESC", (cid,))]
    ueis = [l["uei"] for l in d["locations"]]
    d["officers"] = [dict(r) for r in c.execute(
        f"SELECT name, MAX(last_date) last_date FROM officers WHERE uei IN ({','.join('?' * len(ueis))}) "
        f"GROUP BY name ORDER BY last_date DESC LIMIT 15", ueis)] if ueis else []
    d["sam"] = sam.get(c, d["hq_uei"])
    d["alerts"] = alerts.for_company(c, cid)
    d["sam_available"] = bool(config.SAM_API_KEY) and sam.requests_left(c) > 0
    d["relationship"] = crm.relationship(c, cid)
    d["history"] = crm.history(c, cid)
    d["lists"] = crm.lists(c, company_id=cid)
    return d


@app.post("/api/companies/{cid}/sam")
def company_sam(cid: str):
    c = con()
    row = c.execute("SELECT hq_uei FROM companies WHERE id=?", (cid,)).fetchone()
    if not row:
        raise HTTPException(404, "Not found")
    if not config.SAM_API_KEY:
        raise HTTPException(400, "SAM_API_KEY is not set on the server")
    if sam.requests_left(c) <= 0:
        raise HTTPException(429, "Today's SAM.gov lookups are used up; try again tomorrow")
    sam.lookup_now(c, row["hq_uei"])
    return {"sam": sam.get(c, row["hq_uei"])}


@app.get("/api/export.csv")
def export(request: Request):
    q = dict(request.query_params)
    where, args = _where(q, _me(request))
    order, oargs = _order(q)
    c = con()
    fy = int(db.get_meta(c, "latest_fy", config.current_fy() - 1))
    rows = c.execute(f"""SELECT companies.*, {STATUS_SQL} status, r.note rel_note, r.updated_at rel_updated,
                                (SELECT name FROM bankers b WHERE b.id = r.owner_id) owner_name, s.data sam
                         FROM {FROM} LEFT JOIN sam_entities s ON s.uei = companies.hq_uei
                         {where} ORDER BY {order} LIMIT 20000""", args + oargs)
    near = _near(q) is not None
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Company", "Parent UEI", "Relationship", "Account owner", "Relationship note", "Designated on",
                "HQ address", "City", "State", "ZIP", *(["Miles away"] if near else []),
                f"FY{fy} federal $", f"FY{fy} prime $",
                f"FY{fy} sub $", f"FY{fy - 1} federal $", "Peak year $", "All-years prime $", "All-years sub $",
                "First FY", "Last FY", "Size band", "Locations", "Top NAICS", "Top agency", "Small", "8(a)", "WOSB",
                "SDVOSB", "HUBZone", "Veteran", "Website", "SAM contacts"])
    for r in rows:
        s = json.loads(r["sam"]) if r["sam"] else {}
        pocs = "; ".join(f"{p['name']} ({p['role']})" for p in s.get("points_of_contact", []))
        w.writerow([r["name"], r["id"], crm.STATUSES.get(r["status"], ""), r["owner_name"] or "", r["rel_note"] or "",
                    (r["rel_updated"] or "")[:10], r["address"], r["city"], r["state"], r["zip"],
                    *([_miles(q, r["lat"], r["lon"]) or ""] if near else []), round(r["rev_latest"]),
                    round(r["prime_latest"]), round(r["sub_latest"]), round(r["rev_prior"]), round(r["rev_peak"]),
                    round(r["total_prime"]), round(r["total_sub"]), r["first_fy"], r["last_fy"], r["size_band"],
                    r["n_locations"], r["top_naics"], r["top_agency"], *("Y" if r[f] else "" for f in
                    ("small", "c8a", "woman", "sdvosb", "hubzone", "veteran")), s.get("website") or "", pocs])
    name = f"govconpro-{datetime.now().strftime('%Y%m%d')}.csv"
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- bankers, relationship designations, custom lists ----
def _rule(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except crm.RuleError as e:
        raise HTTPException(400, str(e))


def _company_exists(cid):
    if not con().execute("SELECT 1 FROM companies WHERE id=?", (cid,)).fetchone():
        raise HTTPException(404, "Company not found")


@app.get("/api/bankers")
def list_bankers(all: int = 0):
    return crm.bankers(con(), include_inactive=bool(all))


@app.post("/api/bankers")
async def create_banker(req: Request):
    b = await req.json()
    return _rule(crm.add_banker, con(), b.get("name"), b.get("email"))


@app.patch("/api/bankers/{bid}")
async def edit_banker(bid: int, req: Request):
    b = await req.json()
    return _rule(crm.update_banker, con(), bid, name=b.get("name"), email=b.get("email"), active=b.get("active"))


@app.put("/api/companies/{cid}/relationship")
async def put_relationship(cid: str, req: Request):
    _company_exists(cid)
    b = await req.json()
    me = _me(req)
    rel = _rule(crm.set_relationship, con(), cid, b.get("status"), owner_id=b.get("owner_id"), note=b.get("note"),
                changed_by=me["id"] if me else None)
    # A newly assigned company gets its first contract-update check right away instead of tomorrow.
    if AUTO_REFRESH and rel and rel.get("owner_id") and not con().execute("SELECT 1 FROM alert_watch WHERE company_id=?", (cid,)).fetchone():
        alerts.start_background(cid)
    return {"relationship": rel, "history": crm.history(con(), cid)}


@app.get("/api/lists")
def get_lists():
    return crm.lists(con())


@app.post("/api/lists")
async def new_list(req: Request):
    b = await req.json()
    me = _me(req)
    c = con()
    lst = _rule(crm.create_list, c, b.get("name"), created_by=me["id"] if me else None)
    if b.get("company_ids"):
        crm.add_to_list(c, lst["id"], [str(x) for x in b["company_ids"]][:5000], added_by=me["id"] if me else None)
    return lst


@app.patch("/api/lists/{lid}")
async def edit_list(lid: int, req: Request):
    b = await req.json()
    return _rule(crm.rename_list, con(), lid, b.get("name"))


@app.delete("/api/lists/{lid}")
def drop_list(lid: int):
    _rule(crm.delete_list, con(), lid)
    return {"ok": True}


@app.post("/api/lists/{lid}/companies")
async def list_add(lid: int, req: Request):
    b = await req.json()
    me = _me(req)
    ids = [str(x) for x in (b.get("company_ids") or [])][:5000]
    _rule(crm.add_to_list, con(), lid, ids, added_by=me["id"] if me else None)
    return {"ok": True, "added": len(ids)}


@app.post("/api/lists/{lid}/bulk")
async def list_bulk(lid: int, req: Request):
    """Add every company matching a set of criteria (the same ones the search filters use) to a list."""
    b = await req.json()
    q = {k: str(v) for k, v in (b.get("criteria") or {}).items() if v not in (None, "", [])}
    if not q:
        raise HTTPException(400, "Pick at least one criterion.")
    me = _me(req)
    c = con()
    _rule(crm.get_list, c, lid)
    where, args = _where(q, me)
    before = c.execute("SELECT COUNT(*) FROM list_items WHERE list_id=?", (lid,)).fetchone()[0]
    c.execute(f"""INSERT OR IGNORE INTO list_items (list_id, company_id, added_at, added_by)
                  SELECT ?, companies.id, ?, ? FROM {FROM} {where}""",
              [lid, crm._now(), me["id"] if me else None] + args)
    c.commit()
    after = c.execute("SELECT COUNT(*) FROM list_items WHERE list_id=?", (lid,)).fetchone()[0]
    return {"added": after - before, "total": after}


@app.delete("/api/lists/{lid}/companies/{cid}")
def list_remove(lid: int, cid: str):
    crm.remove_from_list(con(), lid, cid)
    return {"ok": True}


# ---- contract-update alerts for the banker using the app ----
def _need_me(req: Request):
    me = _me(req)
    if not me:
        raise HTTPException(400, "Choose who you are first (tap the person icon at the top).")
    return me


@app.get("/api/alerts")
def alerts_list(request: Request):
    me = _need_me(request)
    q = dict(request.query_params)
    c = con()
    mine = c.execute("SELECT COUNT(*) FROM relationships WHERE owner_id=? AND status != 'archive'", (me["id"],)).fetchone()[0]
    return {"alerts": alerts.for_banker(c, me["id"], q.get("min", 0), q.get("unread") == "1"),
            "unread": alerts.unread_count(c, me["id"], q.get("min", 0)), "watching": mine,
            "last_check": alerts.last_check(c), "checking": alerts.running()}


@app.get("/api/alerts/count")
def alerts_count(request: Request):
    me = _me(request)
    if not me:
        return {"unread": 0}
    return {"unread": alerts.unread_count(con(), me["id"], request.query_params.get("min", 0))}


@app.post("/api/alerts/read")
async def alerts_read(request: Request):
    me = _need_me(request)
    body = await request.json()
    n = alerts.mark_read(con(), me["id"], None if body.get("all") else body.get("ids") or [], body.get("min", 0))
    return {"marked": n}


@app.post("/api/alerts/check")
async def alerts_check(request: Request):
    body = await request.json() if request.headers.get("content-length") not in (None, "0") else {}
    return {"started": alerts.start_background(body.get("company_id"))}


@app.post("/api/admin/refresh")
def admin_refresh():
    if not run.start_background():
        return {"started": False, "status": run.current_status(con())}
    return {"started": True}


# ---- background schedule: weekly data refresh, daily SAM.gov enrichment ----
def refresh_due(c):
    """A refresh is due weekly, and also whenever a state in GOVCON_STATES still has years that were never
    loaded (for example right after new states are added), so they don't wait for the weekly cycle."""
    last = db.get_meta(c, "last_refresh")
    if not last:
        return True, "first load"
    loaded = {r[0] for r in c.execute("SELECT src FROM loaded_files")}
    missing = download.plan(loaded=loaded, refresh_recent=False)
    if missing:
        return True, f"{len(missing)} state-years not loaded yet"
    if datetime.fromisoformat(last) < datetime.now(timezone.utc) - timedelta(days=REFRESH_DAYS):
        return True, "weekly refresh"
    return False, ""


def _scheduler():
    time.sleep(5)
    last_sam_day = None
    while True:
        try:
            c = db.connect()
            due, why = refresh_due(c)
            if due and run.start_background():
                log.info("started refresh in a separate process: %s", why)
            # Contract-update alerts once a day, after USAspending's overnight load (11:00 UTC = 6am Eastern).
            now = datetime.now(timezone.utc)
            lc = alerts.last_check(c)
            if now.hour >= ALERT_HOUR_UTC and (not lc or lc.get("at", "")[:10] != now.date().isoformat()):
                if alerts.start_background():
                    log.info("started daily contract-update check")
            today = datetime.now().date()
            if last_sam_day != today and not run.is_running():
                sam.enrich(c)
                last_sam_day = today
            c.close()
        except Exception:
            log.exception("scheduler")
        time.sleep(3600)


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
