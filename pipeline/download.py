"""Download prime contract transactions and subcontracts from USAspending.

One bulk-download job per (state, fiscal year). USAspending builds each file
on its side (a few minutes each), then we fetch the zip. Finished zips are kept
in RAW_DIR and skipped on later runs, except the two most recent fiscal years,
which are re-downloaded on every refresh because they keep changing.
"""
import json
import logging
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config

log = logging.getLogger("download")
PRIME_TYPES = ["A", "B", "C", "D"]  # BPA calls, purchase orders, delivery orders, definitive contracts


def _post(url: str, body: dict, timeout=120) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _get(url: str, timeout=60) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def zip_path(state: str, fy: int) -> Path:
    return config.RAW_DIR / f"{state}_FY{fy}.zip"


def request_job(state: str, fy: int) -> dict:
    body = {
        "filters": {
            "prime_award_types": PRIME_TYPES,
            "sub_award_types": ["procurement"],
            "date_type": "action_date",
            "date_range": {"start_date": f"{fy - 1}-10-01", "end_date": f"{fy}-09-30"},
            "recipient_locations": [{"country": "USA", "state": state}],
        },
        "file_format": "csv",
    }
    return _post(f"{config.USASPENDING_API}/bulk_download/awards/", body)


def fetch_one(state: str, fy: int, poll_seconds=15, max_wait=3 * 3600) -> Path:
    dest = zip_path(state, fy)
    job = request_job(state, fy)
    name = job["file_name"]
    start = time.time()
    while True:
        time.sleep(poll_seconds)
        try:
            st = _get(f"{config.USASPENDING_API}/download/status?file_name={name}")
        except Exception as e:  # transient network errors while polling
            log.warning("poll %s %s: %s", state, fy, e)
            continue
        if st["status"] == "finished":
            break
        if st["status"] == "failed":
            raise RuntimeError(f"USAspending job failed for {state} FY{fy}: {st.get('message')}")
        if time.time() - start > max_wait:
            raise TimeoutError(f"{state} FY{fy} took too long")
    tmp = dest.with_suffix(".part")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(st["file_url"], timeout=600) as r, open(tmp, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            break
        except Exception as e:
            log.warning("download %s FY%s attempt %s: %s", state, fy, attempt + 1, e)
            time.sleep(10 * (attempt + 1))
    else:
        raise RuntimeError(f"could not download {state} FY{fy}")
    tmp.rename(dest)
    log.info("%s FY%s done (%.1f MB, %ds)", state, fy, dest.stat().st_size / 1e6, time.time() - start)
    return dest


def plan(states=None, first_fy=None, last_fy=None, refresh_recent=True, loaded=None) -> list[tuple[str, int]]:
    """Files still needed. `loaded` is the set of zip names already loaded into the database."""
    loaded = loaded or set()
    states = states or config.STATES
    last_fy = last_fy or config.current_fy()
    first_fy = first_fy or config.FIRST_FY
    todo = []
    # Newest years first so the app becomes useful quickly.
    for fy in range(last_fy, first_fy - 1, -1):
        for st in states:
            recent = fy >= last_fy - 1
            have = zip_path(st, fy).exists() or zip_path(st, fy).name in loaded
            if not have or (recent and refresh_recent):
                todo.append((st, fy))
    return todo


def download_all(states=None, first_fy=None, last_fy=None, workers=4, refresh_recent=True, on_done=None, loaded=None):
    config.RAW_DIR.mkdir(parents=True, exist_ok=True)
    todo = plan(states, first_fy, last_fy, refresh_recent, loaded)
    log.info("%d files to fetch", len(todo))
    failures = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch_one, st, fy): (st, fy) for st, fy in todo}
        for fut in as_completed(futs):
            st, fy = futs[fut]
            try:
                fut.result()
                if on_done:
                    on_done(st, fy)
            except Exception as e:
                log.error("%s FY%s: %s", st, fy, e)
                failures.append((st, fy, str(e)))
    return failures


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    p = argparse.ArgumentParser()
    p.add_argument("--states", default=",".join(config.STATES))
    p.add_argument("--first-fy", type=int, default=config.FIRST_FY)
    p.add_argument("--last-fy", type=int, default=None)
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args()
    fails = download_all(a.states.split(","), a.first_fy, a.last_fy, a.workers)
    print("failures:", fails)
