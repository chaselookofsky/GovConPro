"""Relationship designations, account owners, custom lists, distance and the API around them."""
import importlib

import pytest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVCON_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GOVCON_AUTO_REFRESH", "0")
    monkeypatch.setenv("APP_ACCESS_CODE", "")
    from pipeline import config, db
    importlib.reload(config)
    importlib.reload(db)
    from app import crm, server
    importlib.reload(server)
    c = db.connect()
    # Three companies: McLean VA, Rockville MD, Richmond VA.
    for cid, name, lat, lon, rev in (("A1", "ALPHA LLC", 38.96, -77.22, 5e6), ("B2", "BRAVO INC", 39.08, -77.15, 9e6),
                                     ("C3", "CHARLIE CO", 37.54, -77.44, 2e6)):
        c.execute("INSERT INTO companies (id, name, hq_uei, city, state, lat, lon, rev_latest, prime_latest, sub_latest, "
                  "rev_prior, rev_peak, total_prime, total_sub, size_band, n_locations) "
                  "VALUES (?,?,?,?,?,?,?,?,?,0,0,0,0,0,'$1-10M',1)", (cid, name, cid, "X", "VA", lat, lon, rev, rev))
    c.commit()
    return crm, server, c


def test_rules(env):
    crm, _, c = env
    ann = crm.add_banker(c, "Ann Banker")
    with pytest.raises(crm.RuleError, match="account owner"):
        crm.set_relationship(c, "A1", "prospect")
    r = crm.set_relationship(c, "A1", "prospect", owner_id=ann["id"], changed_by=ann["id"])
    assert r["status"] == "prospect" and r["owner_name"] == "Ann Banker"
    with pytest.raises(crm.RuleError, match="why they left"):
        crm.set_relationship(c, "A1", "former", owner_id=ann["id"], note="   ")
    with pytest.raises(crm.RuleError, match="archived"):
        crm.set_relationship(c, "A1", "archive")
    assert crm.set_relationship(c, "A1", "archive", note="Acquired by a large prime")["note"] == "Acquired by a large prime"
    assert crm.set_relationship(c, "B2", "uqp")["owner_id"] is None  # UQP and Client don't need an owner
    assert crm.set_relationship(c, "B2", "client")["status"] == "client"
    with pytest.raises(crm.RuleError):
        crm.set_relationship(c, "B2", "bogus")
    with pytest.raises(crm.RuleError):
        crm.set_relationship(c, "B2", "client", owner_id=999)
    assert [h["status"] for h in crm.history(c, "A1")] == ["archive", "prospect"]
    assert crm.set_relationship(c, "A1", None) is None


def test_cannot_deactivate_banker_with_prospects(env):
    crm, _, c = env
    ann = crm.add_banker(c, "Ann")
    crm.set_relationship(c, "A1", "prospect", owner_id=ann["id"])
    with pytest.raises(crm.RuleError, match="Reassign"):
        crm.update_banker(c, ann["id"], active=False)
    with pytest.raises(crm.RuleError, match="already"):
        crm.add_banker(c, "ann")


def test_api_mine_lists_and_distance(env):
    crm, server, c = env
    from fastapi.testclient import TestClient
    t = TestClient(server.app)
    ann = t.post("/api/bankers", json={"name": "Ann"}).json()
    bob = t.post("/api/bankers", json={"name": "Bob"}).json()
    H = {"X-Banker": str(ann["id"])}
    # Rules come back as readable 400s.
    r = t.put("/api/companies/A1/relationship", json={"status": "prospect"}, headers=H)
    assert r.status_code == 400 and "account owner" in r.json()["detail"]
    assert t.put("/api/companies/A1/relationship", json={"status": "prospect", "owner_id": ann["id"]}, headers=H).status_code == 200
    t.put("/api/companies/B2/relationship", json={"status": "client", "owner_id": bob["id"]}, headers=H)
    t.put("/api/companies/C3/relationship", json={"status": "archive", "note": "Out of business", "owner_id": ann["id"]}, headers=H)

    mine = t.get("/api/companies?owner=me&status=uqp,prospect,client,former", headers=H).json()
    assert [x["id"] for x in mine["rows"]] == ["A1"]
    assert mine["rows"][0]["owner_name"] == "Ann" and mine["rows"][0]["status"] == "prospect"
    # Archived companies drop out of the everyday list but can be asked for.
    assert {x["id"] for x in t.get("/api/companies").json()["rows"]} == {"A1", "B2"}
    assert [x["id"] for x in t.get("/api/companies?status=archive").json()["rows"]] == ["C3"]
    assert t.get("/api/companies/C3").json()["history"][0]["changed_by_name"] == "Ann"

    # Distance from Tysons: McLean is closest, then Rockville; Richmond is ~90 miles.
    near = "38.92,-77.23"
    rows = t.get(f"/api/companies?near={near}&sort=distance&status=prospect,client,archive").json()["rows"]
    assert [x["id"] for x in rows] == ["A1", "B2", "C3"]
    assert rows[0]["miles"] < 5 and 80 < rows[2]["miles"] < 100
    within = t.get(f"/api/companies?near={near}&radius=25&status=prospect,client,archive").json()
    assert within["total"] == 2

    # Custom lists.
    lst = t.post("/api/lists", json={"name": "Tysons targets", "company_ids": ["A1"]}, headers=H).json()
    assert t.post("/api/lists", json={"name": "tysons TARGETS"}).status_code == 400
    t.post(f"/api/lists/{lst['id']}/companies", json={"company_ids": ["C3", "B2"]})
    assert t.get(f"/api/companies?list={lst['id']}").json()["total"] == 3  # archived still shows inside a list
    t.delete(f"/api/lists/{lst['id']}/companies/B2")
    assert t.get("/api/lists").json()[0]["n"] == 2
    assert t.get("/api/lists").json()[0]["created_by_name"] == "Ann"
    detail = t.get("/api/companies/A1").json()
    assert detail["lists"][0]["has"] is True
    ids = t.get("/api/companies?ids_only=1").json()
    assert set(ids) == {"A1", "B2"}
    assert "Relationship" in t.get(f"/api/export.csv?list={lst['id']}&near={near}").text.splitlines()[0]
    t.delete(f"/api/lists/{lst['id']}")
    assert t.get("/api/lists").json() == []


def test_crm_survives_rebuild(env):
    """The pipeline wipes and rebuilds companies; designations and lists must stay put."""
    crm, _, c = env
    ann = crm.add_banker(c, "Ann")
    crm.set_relationship(c, "A1", "prospect", owner_id=ann["id"])
    lst = crm.create_list(c, "Keep")
    crm.add_to_list(c, lst["id"], ["A1"])
    c.execute("DELETE FROM companies")
    c.execute("INSERT INTO companies (id, name) VALUES ('A1', 'ALPHA LLC')")
    c.commit()
    assert crm.relationship(c, "A1")["status"] == "prospect"
    assert crm.lists(c, company_id="A1")[0]["has"] is True


def test_default_uqp_and_bulk_add_by_criteria(env):
    crm, server, c = env
    from fastapi.testclient import TestClient
    t = TestClient(server.app)
    c.execute("UPDATE companies SET city='RESTON', zip='20190' WHERE id='A1'")
    c.execute("UPDATE companies SET city='ROCKVILLE', state='MD', zip='20850' WHERE id='B2'")
    c.execute("UPDATE companies SET city='RICHMOND', zip='23219' WHERE id='C3'")
    c.commit()
    ann = t.post("/api/bankers", json={"name": "Ann"}).json()
    # Nobody designated anything yet: all three count as UQP.
    assert t.get("/api/companies?status=uqp").json()["total"] == 3
    assert {r["status"] for r in t.get("/api/companies").json()["rows"]} == {"uqp"}
    t.put("/api/companies/B2/relationship", json={"status": "client", "owner_id": ann["id"]})
    assert t.get("/api/companies?status=uqp").json()["total"] == 2

    # Criteria filters: city (case-insensitive, several), ZIP prefix, revenue range.
    assert t.get("/api/companies?city=reston,richmond").json()["total"] == 2
    assert [r["id"] for r in t.get("/api/companies?zip=201").json()["rows"]] == ["A1"]
    assert {r["id"] for r in t.get("/api/companies?min=4000000").json()["rows"]} == {"A1", "B2"}
    assert [r["id"] for r in t.get("/api/companies?min=4000000&max=6000000").json()["rows"]] == ["A1"]

    lst = t.post("/api/lists", json={"name": "VA UQPs"}).json()
    r = t.post(f"/api/lists/{lst['id']}/bulk", json={"criteria": {"status": "uqp", "states": "VA", "min": 1000000}}).json()
    assert r == {"added": 2, "total": 2}  # A1 and C3; B2 is a client in MD
    again = t.post(f"/api/lists/{lst['id']}/bulk", json={"criteria": {"status": "uqp,client", "states": "VA,MD"}}).json()
    assert again == {"added": 1, "total": 3}  # only B2 is new; duplicates skipped
    assert t.post(f"/api/lists/{lst['id']}/bulk", json={"criteria": {}}).status_code == 400
    assert t.post("/api/lists/999/bulk", json={"criteria": {"status": "uqp"}}).status_code == 400


def test_dba_falls_back_to_sam(env):
    crm, server, c = env
    import json
    from fastapi.testclient import TestClient
    t = TestClient(server.app)
    c.execute("UPDATE companies SET dba='ALPHA TECH' WHERE id='A1'")
    c.execute("INSERT INTO sam_entities VALUES ('B2', '2026-12-01', 1, ?)", (json.dumps({"found": True, "dba": "BRAVO LABS"}),))
    c.execute("INSERT INTO sam_entities VALUES ('C3', '2026-12-01', 1, ?)", (json.dumps({"found": True, "dba": "Charlie Co"}),))
    c.commit()
    rows = {r["id"]: r["dba"] for r in t.get("/api/companies").json()["rows"]}
    assert rows == {"A1": "ALPHA TECH", "B2": "BRAVO LABS", "C3": None}  # C3's SAM DBA just repeats its name
    assert [r["id"] for r in t.get("/api/companies?q=labs").json()["rows"]] == ["B2"]
    assert t.get("/api/companies/B2").json()["dba"] == "BRAVO LABS"


def test_company_links(env):
    crm, server, c = env
    from fastapi.testclient import TestClient
    t = TestClient(server.app)
    assert t.get("/api/companies/A1").json()["links"] == {"website": "", "linkedin": ""}
    r = t.put("/api/companies/A1/links", json={"website": "alpha.com", "linkedin": "linkedin.com/company/alpha"})
    assert r.status_code == 200 and r.json()["website"] == "https://alpha.com"
    assert r.json()["linkedin"] == "https://linkedin.com/company/alpha"
    assert t.put("/api/companies/A1/links", json={"linkedin": "https://facebook.com/alpha"}).status_code == 400
    assert t.put("/api/companies/A1/links", json={"website": "not a site"}).status_code == 400
    # Changing one keeps the other; blank clears.
    t.put("/api/companies/A1/links", json={"website": ""})
    assert t.get("/api/companies/A1").json()["links"]["linkedin"] == "https://linkedin.com/company/alpha"
    assert t.get("/api/companies/A1").json()["links"]["website"] == ""
    assert "https://linkedin.com/company/alpha" in t.get("/api/export.csv").text
