"""GovConPro web server: JSON API + the single-page app."""
import csv
import hashlib
import hmac
import io
import json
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

from pipeline import config, db, run, sam

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("server")
STATIC = Path(__file__).parent / "static"
ACCESS_CODE = os.environ.get("APP_ACCESS_CODE", "")
COOKIE = "gcp_access"
AUTO_REFRESH = os.environ.get("GOVCON_AUTO_REFRESH", "1") == "1"
REFRESH_DAYS = int(os.environ.get("GOVCON_REFRESH_DAYS", "7"))

@asynccontextmanager
async def lifespan(_app):
    db.connect().close()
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
    return {"ok": True, "companies": n, "refresh": run.status["stage"]}


@app.get("/api/meta")
def meta():
    c = con()
    files = c.execute("SELECT state, MIN(fy) a, MAX(fy) b, COUNT(*) n FROM loaded_files GROUP BY state").fetchall()
    return {
        "states": config.STATES,
        "loaded": {r["state"]: {"first_fy": r["a"], "last_fy": r["b"], "files": r["n"]} for r in files},
        "latest_fy": int(db.get_meta(c, "latest_fy", config.current_fy() - 1)),
        "companies": c.execute("SELECT COUNT(*) FROM companies").fetchone()[0],
        "last_refresh": db.get_meta(c, "last_refresh"),
        "refresh": run.status,
        "sam": {"configured": bool(config.SAM_API_KEY), "requests_left_today": sam.requests_left(c),
                "cached": c.execute("SELECT COUNT(*) FROM sam_entities WHERE found=1").fetchone()[0]},
    }


SORTS = {"rev_latest": "rev_latest", "rev_prior": "rev_prior", "rev_peak": "rev_peak", "total": "(total_prime+total_sub)",
         "sub_latest": "sub_latest", "name": "name", "growth": "(rev_latest - rev_prior)", "locations": "n_locations"}
FLAG_COLS = {"small", "woman", "veteran", "sdvosb", "c8a", "hubzone", "minority"}
BANDS = ["Under $1M", "$1-10M", "$10-50M", "$50-250M", "$250M-2B", "$2B+"]


def _where(q: dict):
    w, args = [], []
    if q.get("q"):
        w.append("(name LIKE ? OR city LIKE ? OR top_naics LIKE ? OR id = ?)")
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
    return ("WHERE " + " AND ".join(w)) if w else "", args


LIST_COLS = ("id, name, city, state, zip, lat, lon, rev_latest, prime_latest, sub_latest, rev_prior, rev_peak, "
             "total_prime, total_sub, first_fy, last_fy, n_locations, size_band, top_naics, top_agency, hq_inferred, "
             "small, woman, veteran, sdvosb, c8a, hubzone, minority")


@app.get("/api/companies")
def companies(request: Request):
    q = dict(request.query_params)
    where, args = _where(q)
    order = SORTS.get(q.get("sort", "rev_latest"), "rev_latest")
    direction = "ASC" if q.get("dir") == "asc" else "DESC"
    limit = min(int(q.get("limit", 50)), 500)
    offset = int(q.get("offset", 0))
    c = con()
    total = c.execute(f"SELECT COUNT(*), SUM(prime_latest), SUM(sub_latest) FROM companies {where}", args).fetchone()
    rows = c.execute(f"SELECT {LIST_COLS} FROM companies {where} ORDER BY {order} {direction}, id LIMIT ? OFFSET ?",
                     args + [limit, offset]).fetchall()
    return {"total": total[0], "area_prime_latest": total[1] or 0, "area_sub_latest": total[2] or 0,
            "rows": [dict(r) for r in rows]}


@app.get("/api/map")
def map_points(request: Request):
    q = dict(request.query_params)
    where, args = _where(q)
    where = (where + " AND " if where else "WHERE ") + "lat IS NOT NULL"
    rows = con().execute(f"SELECT id, name, lat, lon, rev_latest, size_band FROM companies {where} "
                         f"ORDER BY rev_latest DESC LIMIT 20000", args).fetchall()
    return [[r["id"], r["name"], r["lat"], r["lon"], r["rev_latest"], r["size_band"]] for r in rows]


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
    d["sam_available"] = bool(config.SAM_API_KEY) and sam.requests_left(c) > 0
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
    where, args = _where(q)
    order = SORTS.get(q.get("sort", "rev_latest"), "rev_latest")
    c = con()
    fy = int(db.get_meta(c, "latest_fy", config.current_fy() - 1))
    rows = c.execute(f"""SELECT c.*, s.data sam FROM companies c LEFT JOIN sam_entities s ON s.uei = c.hq_uei
                         {where} ORDER BY {order} DESC LIMIT 20000""", args)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Company", "Parent UEI", "HQ address", "City", "State", "ZIP", f"FY{fy} federal $", f"FY{fy} prime $",
                f"FY{fy} sub $", f"FY{fy - 1} federal $", "Peak year $", "All-years prime $", "All-years sub $",
                "First FY", "Last FY", "Size band", "Locations", "Top NAICS", "Top agency", "Small", "8(a)", "WOSB",
                "SDVOSB", "HUBZone", "Veteran", "Website", "SAM contacts"])
    for r in rows:
        s = json.loads(r["sam"]) if r["sam"] else {}
        pocs = "; ".join(f"{p['name']} ({p['role']})" for p in s.get("points_of_contact", []))
        w.writerow([r["name"], r["id"], r["address"], r["city"], r["state"], r["zip"], round(r["rev_latest"]),
                    round(r["prime_latest"]), round(r["sub_latest"]), round(r["rev_prior"]), round(r["rev_peak"]),
                    round(r["total_prime"]), round(r["total_sub"]), r["first_fy"], r["last_fy"], r["size_band"],
                    r["n_locations"], r["top_naics"], r["top_agency"], *("Y" if r[f] else "" for f in
                    ("small", "c8a", "woman", "sdvosb", "hubzone", "veteran")), s.get("website") or "", pocs])
    name = f"govconpro-{datetime.now().strftime('%Y%m%d')}.csv"
    return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/admin/refresh")
def admin_refresh():
    if run.status["running"]:
        return {"started": False, "status": run.status}
    threading.Thread(target=run.refresh, daemon=True).start()
    return {"started": True}


# ---- background schedule: weekly data refresh, daily SAM.gov enrichment ----
def _scheduler():
    time.sleep(5)
    last_sam_day = None
    while True:
        try:
            c = db.connect()
            last = db.get_meta(c, "last_refresh")
            due = not last or datetime.fromisoformat(last) < datetime.now(timezone.utc) - timedelta(days=REFRESH_DAYS)
            if due and not run.status["running"]:
                log.info("starting scheduled refresh")
                run.refresh()
            today = datetime.now().date()
            if last_sam_day != today and not run.status["running"]:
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
