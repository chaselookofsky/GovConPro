"""Full refresh: download new data, load it, roll up companies, then enrich from SAM.gov.

The web server runs this as a separate process (start_background), so the memory used by a
refresh is handed back when it finishes and the app itself stays small. Progress is shared
through the database's meta table.
"""
import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import config, db, download, load, rollup, sam

log = logging.getLogger("refresh")
KEEP_ZIPS = os.environ.get("GOVCON_KEEP_ZIPS", "0") == "1"  # delete raw downloads after loading to save disk
_lock = threading.Lock()
IDLE = {"running": False, "stage": "idle", "started": None, "finished": None, "error": None, "files_done": 0,
        "files_total": 0, "pid": None}
status = dict(IDLE)
_child = None
REBUILD_EVERY = int(os.environ.get("GOVCON_REBUILD_MINUTES", "20")) * 60
_last_rebuild = time.monotonic()


def _save(con):
    db.set_meta(con, "refresh_status", json.dumps(status))


def _pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def current_status(con=None) -> dict:
    """Refresh progress as recorded by whichever process is running it."""
    own = con is None
    con = con or db.connect()
    try:
        st = {**IDLE, **json.loads(db.get_meta(con, "refresh_status") or "{}")}
    finally:
        if own:
            con.close()
    running_here = _child is not None and _child.poll() is None
    if st["running"] and not running_here and not _pid_alive(st.get("pid")):
        st.update(running=False, stage="idle", error=st.get("error") or "interrupted; will resume")
    return st


def clear_stale():
    """Called when the web server starts: no refresh can still be running from before a restart."""
    con = db.connect()
    try:
        st = {**IDLE, **json.loads(db.get_meta(con, "refresh_status") or "{}")}
        if st["running"]:
            st.update(running=False, stage="idle", pid=None, error="interrupted by a restart; will resume")
            db.set_meta(con, "refresh_status", json.dumps(st))
    finally:
        con.close()


def is_running() -> bool:
    return current_status()["running"]


def start_background() -> bool:
    """Start a refresh in its own process unless one is already going."""
    global _child
    if is_running():
        return False
    _child = subprocess.Popen([sys.executable, "-m", "pipeline.run"], cwd=Path(__file__).resolve().parent.parent)
    return True


def refresh(workers=3, states=None, first_fy=None):
    if not _lock.acquire(blocking=False):
        log.info("refresh already running")
        return False
    con = db.connect()
    status.update(running=True, stage="downloading", started=datetime.now(timezone.utc).isoformat(), error=None,
                  files_done=0, pid=os.getpid())
    _save(con)
    try:
        load.load_pending(con, delete_after=not KEEP_ZIPS)  # anything left over from an interrupted run
        loaded = {r[0] for r in con.execute("SELECT src FROM loaded_files")}
        todo = download.plan(states, first_fy, loaded=loaded)
        status["files_total"] = len(todo)
        _save(con)
        lock = threading.Lock()

        def on_done(st, fy):
            # Load each file as it arrives and rebuild every few files so the app fills in progressively.
            with lock:
                load.load_pending(con, delete_after=not KEEP_ZIPS)
                status["files_done"] += 1
                # Rebuild companies soon after the first files, then every 20 minutes, so the app fills in
                # progressively without spending most of a long first load re-grouping.
                global _last_rebuild
                if status["files_done"] == 3 or time.monotonic() - _last_rebuild > REBUILD_EVERY:
                    _last_rebuild = time.monotonic()
                    status["stage"] = "updating companies"
                    _save(con)
                    rollup.rebuild(con)
                    status["stage"] = "downloading"
                _save(con)

        fails = download.download_all(states, first_fy, workers=workers, on_done=on_done, loaded=loaded)
        status["stage"] = "loading"
        _save(con)
        load.load_pending(con, delete_after=not KEEP_ZIPS)
        status["stage"] = "rolling up"
        _save(con)
        rollup.rebuild(con)
        status["stage"] = "SAM.gov contacts"
        _save(con)
        sam.enrich(con)
        if fails:  # leave last_refresh alone so the hourly scheduler retries the missing files
            status["error"] = f"{len(fails)} files failed; retrying within the hour"
        else:
            db.set_meta(con, "last_refresh", datetime.now(timezone.utc).isoformat())
    except Exception as e:  # keep the app alive whatever happens
        log.exception("refresh failed")
        status["error"] = str(e)
    finally:
        status.update(running=False, stage="idle", finished=datetime.now(timezone.utc).isoformat(), pid=None)
        _save(con)
        con.close()
        _lock.release()
    return True


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    refresh()
