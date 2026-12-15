"""Contract-update alerts, with USAspending replaced by canned responses."""
import importlib
from datetime import date

import pytest


def prime(gid, mod, amt, d="2026-12-10", agency="DEPARTMENT OF DEFENSE"):
    return {"Award ID": gid.split("_")[2], "Mod": mod, "Recipient Name": "ACME FEDERAL LLC", "Recipient UEI": "CHILD0000001",
            "Action Date": d, "Transaction Amount": amt, "Awarding Agency": agency,
            "Transaction Description": "IT SUPPORT", "generated_internal_id": gid}


def sub(sid, amt, d):
    return {"Sub-Award ID": sid, "Sub-Award Amount": amt, "Sub-Award Date": d, "Sub-Awardee Name": "ACME FEDERAL LLC",
            "Prime Recipient Name": "BIG PRIME INC", "Awarding Agency": "Department of the Navy",
            "Sub-Award Description": "ENGINEERING", "Prime Award ID": "N001", "prime_award_generated_internal_id": "CONT_AWD_N001_97"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVCON_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GOVCON_DB_FILE", str(tmp_path / "a.sqlite"))
    monkeypatch.setenv("GOVCON_AUTO_REFRESH", "0")
    from pipeline import config
    importlib.reload(config)
    from pipeline import db, alerts
    importlib.reload(db)
    importlib.reload(alerts)
    con = db.connect()
    con.execute("INSERT INTO companies (id, name) VALUES ('PARENT000001', 'ACME HOLDINGS INC')")
    con.execute("INSERT INTO company_locations (id, uei, name, prime, sub, is_hq) VALUES ('PARENT000001','CHILD0000001','ACME',1,0,0)")
    con.execute("INSERT INTO bankers (id, name, active) VALUES (1, 'Pat Banker', 1), (2, 'Lee Other', 1)")
    con.execute("INSERT INTO relationships (company_id, status, owner_id) VALUES ('PARENT000001', 'prospect', 1)")
    con.commit()
    responses = {"prime": [prime("CONT_AWD_A1_97", "0", 500000), prime("CONT_AWD_A2_97", "P00003", 20000),
                           prime("CONT_AWD_A3_97", "P00001", -75000)],
                 "sub": [sub("S-1", 120000, "2026-12-08"), sub("S-OLD", 99000, "2026-09-01")]}
    calls = []

    def fake_post(path, body, tries=3):
        calls.append((path, body))
        kind = "sub" if body.get("subawards") else "prime"
        return {"results": responses[kind], "page_metadata": {"hasNext": False}}

    monkeypatch.setattr(alerts, "_post", fake_post)
    return con, alerts, responses, calls


def test_check_and_dedupe(env):
    con, alerts, responses, calls = env
    assert alerts.check_company(con, "PARENT000001", today=date(2026, 12, 15)) == 4  # subcontract from before Sep 16 skipped
    terms = calls[0][1]["filters"]["recipient_search_text"]
    assert terms == ["PARENT000001", "CHILD0000001"]
    assert calls[0][1]["filters"]["time_period"][0]["date_type"] == "last_modified_date"
    assert calls[0][1]["filters"]["time_period"][0]["start_date"] == "2026-09-16"  # first check: 3 months back
    kinds = {r["kind"] for r in con.execute("SELECT kind FROM alerts")}
    assert kinds == {"new award", "modification", "deobligation", "subcontract"}
    # same data again: nothing new
    assert alerts.check_company(con, "PARENT000001", today=date(2026, 12, 16)) == 0
    responses["prime"].append(prime("CONT_AWD_A1_97", "P00001", 1000000, d="2026-12-16"))
    assert alerts.check_company(con, "PARENT000001", today=date(2026, 12, 17)) == 1


def test_banker_views(env):
    con, alerts, *_ = env
    alerts.check_company(con, "PARENT000001", today=date(2026, 12, 15))
    assert alerts.unread_count(con, 1) == 4
    assert alerts.unread_count(con, 1, 100000) == 2   # $500K award and $120K sub (the -$75K is under $100K)
    assert alerts.unread_count(con, 2) == 0          # not Lee's company
    first = alerts.for_banker(con, 1)[0]
    alerts.mark_read(con, 1, [first["id"]])
    assert alerts.unread_count(con, 1) == 3
    alerts.mark_read(con, 1, None)
    assert alerts.unread_count(con, 1) == 0
    con.execute("UPDATE relationships SET status='archive'")
    assert alerts.for_banker(con, 1) == []          # archived companies stop showing


def test_api(env):
    con, alerts, *_ = env
    alerts.check_company(con, "PARENT000001", today=date(2026, 12, 15))
    import app.server as server
    importlib.reload(server)
    from fastapi.testclient import TestClient
    with TestClient(server.app) as c:
        assert c.get("/api/alerts").status_code == 400            # no banker chosen
        assert c.get("/api/alerts/count").json() == {"unread": 0}
        h = {"X-Banker": "1"}
        d = c.get("/api/alerts?min=25000", headers=h).json()
        assert d["unread"] == 3 and d["watching"] == 1 and len(d["alerts"]) == 3
        assert c.post("/api/alerts/read", json={"all": True, "min": 25000}, headers=h).json()["marked"] == 3
        assert c.get("/api/alerts/count", headers=h).json()["unread"] == 1  # the $20K one is still unread
        assert len(c.get("/api/companies/PARENT000001").json()["alerts"]) == 4
