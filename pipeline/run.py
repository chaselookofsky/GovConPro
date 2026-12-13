"""Full refresh: download new data, load it, roll up companies, then enrich from SAM.gov."""
import logging
import os
import threading
from datetime import datetime, timezone

from . import config, db, download, load, rollup, sam

log = logging.getLogger("refresh")
KEEP_ZIPS = os.environ.get("GOVCON_KEEP_ZIPS", "0") == "1"  # delete raw downloads after loading to save disk
_lock = threading.Lock()
status = {"running": False, "stage": "idle", "started": None, "finished": None, "error": None, "files_done": 0, "files_total": 0}


def refresh(workers=3, states=None, first_fy=None):
    if not _lock.acquire(blocking=False):
        log.info("refresh already running")
        return False
    con = db.connect()
    status.update(running=True, stage="downloading", started=datetime.now(timezone.utc).isoformat(), error=None, files_done=0)
    try:
        load.load_pending(con, delete_after=not KEEP_ZIPS)  # anything left over from an interrupted run
        loaded = {r[0] for r in con.execute("SELECT src FROM loaded_files")}
        todo = download.plan(states, first_fy, loaded=loaded)
        status["files_total"] = len(todo)
        lock = threading.Lock()

        def on_done(st, fy):
            # Load each file as it arrives and rebuild every few files so the app fills in progressively.
            with lock:
                load.load_pending(con, delete_after=not KEEP_ZIPS)
                status["files_done"] += 1
                if status["files_done"] % 6 == 0:
                    rollup.rebuild(con)

        fails = download.download_all(states, first_fy, workers=workers, on_done=on_done, loaded=loaded)
        status["stage"] = "loading"
        load.load_pending(con, delete_after=not KEEP_ZIPS)
        status["stage"] = "rolling up"
        rollup.rebuild(con)
        status["stage"] = "SAM.gov contacts"
        sam.enrich(con)
        if fails:  # leave last_refresh alone so the hourly scheduler retries the missing files
            status["error"] = f"{len(fails)} files failed; retrying within the hour"
        else:
            db.set_meta(con, "last_refresh", datetime.now(timezone.utc).isoformat())
    except Exception as e:  # keep the app alive whatever happens
        log.exception("refresh failed")
        status["error"] = str(e)
    finally:
        status.update(running=False, stage="idle", finished=datetime.now(timezone.utc).isoformat())
        con.close()
        _lock.release()
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    refresh()
