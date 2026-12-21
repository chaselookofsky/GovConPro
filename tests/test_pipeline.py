"""End-to-end test on a tiny synthetic USAspending download."""
import csv
import io
import importlib
import zipfile

import pytest

PRIME_COLS = ["recipient_uei", "recipient_duns", "recipient_name", "federal_action_obligation", "action_date_fiscal_year",
              "naics_code", "naics_description", "awarding_agency_name", "action_date", "recipient_parent_uei",
              "recipient_parent_duns", "recipient_parent_name", "recipient_address_line_1", "recipient_address_line_2",
              "recipient_city_name", "recipient_state_code", "recipient_zip_4_code", "recipient_county_name",
              "recipient_phone_number", "contracting_officers_determination_of_business_size_code",
              "woman_owned_business", "women_owned_small_business", "veteran_owned_business",
              "service_disabled_veteran_owned_business", "c8a_program_participant", "sba_certified_8a_joint_venture",
              "historically_underutilized_business_zone_hubzone_firm", "minority_owned_business",
              "highly_compensated_officer_1_name"]
SUB_COLS = ["subawardee_uei", "subawardee_duns", "subawardee_name", "subaward_amount", "prime_award_amount",
            "prime_award_unique_key", "subaward_number", "subaward_action_date", "subaward_action_date_fiscal_year",
            "prime_awardee_parent_name", "prime_awardee_name", "subawardee_business_types", "subawardee_parent_uei",
            "subawardee_parent_duns", "subawardee_parent_name", "subawardee_address_line_1", "subawardee_city_name",
            "subawardee_state_code", "subawardee_zip_code"]


def prime(uei, name, amt, parent="", parent_name="", zip_="22102", date="2025-03-01", fy="2025", small="S", officer=""):
    return {"recipient_uei": uei, "recipient_name": name, "federal_action_obligation": amt, "action_date_fiscal_year": fy,
            "naics_code": "541512", "naics_description": "COMPUTER SYSTEMS DESIGN SERVICES", "awarding_agency_name": "DEPARTMENT OF DEFENSE",
            "action_date": date, "recipient_parent_uei": parent, "recipient_parent_name": parent_name,
            "recipient_address_line_1": "1 MAIN ST", "recipient_city_name": "MCLEAN", "recipient_state_code": "VA",
            "recipient_zip_4_code": zip_ + "1234", "contracting_officers_determination_of_business_size_code": small,
            "woman_owned_business": "t", "c8a_program_participant": "f", "highly_compensated_officer_1_name": officer}


def sub(uei, name, amt, prime_amt="1000000", num="S1", date="2025-05-01"):
    return {"subawardee_uei": uei, "subawardee_name": name, "subaward_amount": amt, "prime_award_amount": prime_amt,
            "prime_award_unique_key": "K1", "subaward_number": num, "subaward_action_date": date,
            "subaward_action_date_fiscal_year": "2025", "prime_awardee_parent_name": "BIG PRIME INC",
            "subawardee_business_types": "FOR-PROFIT ORGANIZATION,SERVICE DISABLED VETERAN OWNED",
            "subawardee_address_line_1": "9 SIDE ST", "subawardee_city_name": "ROCKVILLE", "subawardee_state_code": "MD",
            "subawardee_zip_code": "20850"}


def make_zip(path, primes, subs):
    with zipfile.ZipFile(path, "w") as z:
        for name, cols, rows in (("All_Contracts_PrimeTransactions_1.csv", PRIME_COLS, primes),
                                 ("All_Contracts_Subawards_1.csv", SUB_COLS, subs)):
            buf = io.StringIO()
            w = csv.DictWriter(buf, cols)
            w.writeheader()
            for r in rows:
                w.writerow({c: r.get(c, "") for c in cols})
            z.writestr(name, buf.getvalue())


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("GOVCON_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GOVCON_DB_FILE", str(tmp_path / "t.sqlite"))
    monkeypatch.setenv("GOVCON_AUTO_REFRESH", "0")
    from pipeline import config
    importlib.reload(config)
    config.current_fy = lambda today=None: 2026  # latest complete FY = 2025
    from pipeline import db, load, rollup
    for m in (db, load, rollup):
        importlib.reload(m)
    config.RAW_DIR.mkdir(parents=True)
    make_zip(config.RAW_DIR / "VA_FY2025.zip", [
        prime("PARENT00001", "ACME HOLDINGS INC", "500000", parent="PARENT00001", parent_name="ACME HOLDINGS INC", officer="Jane  Doe"),
        prime("CHILD000001", "ACME FEDERAL LLC", "250000", parent="PARENT00001", parent_name="ACME HOLDINGS INC", zip_="20001"),
        prime("CHILD000001", "ACME FEDERAL LLC", "-50000", parent="PARENT00001", parent_name="ACME HOLDINGS INC", zip_="20001"),
        prime("SOLO0000001", "SOLO CO", "100", fy="2024", date="2024-02-01"),
        prime("OLDCO000001", "OLD CO", "5000", fy="2019", date="2019-02-01"),  # nothing in the last 3 FYs
        prime("", "MISCELLANEOUS FOREIGN AWARDEES", "9999999"),
    ], [
        sub("SUBONLY0001", "TINY SUB LLC", "40000"),
        sub("SUBONLY0001", "TINY SUB LLC", "40000"),               # duplicate report: dropped
        sub("SUBONLY0001", "TINY SUB LLC", "5000000000", num="S2"),  # bigger than its prime: dropped
    ])
    con = db.connect()
    load.load_pending(con)
    rollup.rebuild(con)
    return con


def test_rollup(env):
    con = env
    acme = dict(con.execute("SELECT * FROM companies WHERE id='PARENT00001'").fetchone())
    assert acme["name"] == "ACME HOLDINGS INC"
    assert acme["rev_latest"] == pytest.approx(700000)
    assert acme["n_locations"] == 2 and acme["hq_inferred"] == 0 and acme["zip"] == "22102"
    assert acme["woman"] == 1 and acme["small"] == 1
    assert acme["lat"] is not None
    subco = dict(con.execute("SELECT * FROM companies WHERE id='SUBONLY0001'").fetchone())
    assert subco["sub_latest"] == pytest.approx(40000) and subco["prime_latest"] == 0
    assert subco["sdvosb"] == 1 and subco["state"] == "MD"
    assert con.execute("SELECT prime_name FROM company_primes WHERE id='SUBONLY0001'").fetchone()[0] == "BIG PRIME INC"
    assert con.execute("SELECT COUNT(*) FROM companies WHERE name LIKE 'MISC%'").fetchone()[0] == 0
    assert con.execute("SELECT name FROM officers").fetchone()[0] == "Jane Doe"
    solo = dict(con.execute("SELECT * FROM companies WHERE id='SOLO0000001'").fetchone())
    assert solo["rev_latest"] == 0 and solo["rev_prior"] == 100


def test_reload_replaces_file(env):
    from pipeline import load
    con = env
    load.load_pending(con, force=True)
    assert con.execute("SELECT SUM(amount) FROM agg_prime WHERE uei='PARENT00001'").fetchone()[0] == 500000


def test_api(env, monkeypatch):
    monkeypatch.setenv("APP_ACCESS_CODE", "secret")
    import app.server as server
    importlib.reload(server)
    from fastapi.testclient import TestClient
    with TestClient(server.app) as c:
        assert c.get("/api/companies").status_code == 401
        assert c.post("/api/login", json={"code": "nope"}).status_code == 401
        assert c.post("/api/login", json={"code": "secret"}).status_code == 200
        r = c.get("/api/companies?sort=rev_latest").json()
        assert r["rows"][0]["id"] == "PARENT00001" and r["total"] == 3
        assert c.get("/api/companies?flags=sdvosb").json()["total"] == 1
        assert c.get("/api/companies?states=MD").json()["total"] == 1
        d = c.get("/api/companies/PARENT00001").json()
        assert len(d["locations"]) == 2 and d["years"][0]["fy"] == 2025
        assert "ACME HOLDINGS INC" in c.get("/api/export.csv").text
        meta = c.get("/api/meta").json()
        assert meta["companies"] == 3 and meta["by_state"] == {"VA": 2, "MD": 1}
        assert meta["loaded"]["VA"]["files"] == 1 and meta["files_per_state"] >= 1
        m = c.get("/api/map").json()
        assert m["total"] == 3 and len(m["points"]) == 3
        assert c.get("/api/map?view=0,-80,1,-79").json()["total"] == 0


def test_refresh_due_when_states_added(env, monkeypatch):
    """After the weekly refresh has run, adding states must still start a load right away."""
    from datetime import datetime, timezone
    from pipeline import config, db
    import app.server as server
    importlib.reload(server)
    con = env
    monkeypatch.setattr(config, "FIRST_FY", 2025)
    monkeypatch.setattr(config, "STATES", ["VA"])
    con.execute("INSERT OR REPLACE INTO loaded_files (src, state, fy) VALUES ('VA_FY2026.zip', 'VA', 2026)")
    con.commit()
    db.set_meta(con, "last_refresh", datetime.now(timezone.utc).isoformat())
    assert server.refresh_due(con) == (False, "")
    monkeypatch.setattr(config, "STATES", ["VA", "PA"])
    due, why = server.refresh_due(con)
    assert due and why == "2 state-years not loaded yet"


def test_auto_archive(env, monkeypatch):
    """Companies with no federal dollars in the last 3 fiscal years are archived unless a banker says otherwise."""
    con = env
    flags = dict(con.execute("SELECT id, active3 FROM companies").fetchall())
    assert flags["OLDCO000001"] == 0 and flags["SOLO0000001"] == 1 and flags["PARENT00001"] == 1
    import app.server as server
    importlib.reload(server)
    from fastapi.testclient import TestClient
    with TestClient(server.app) as c:
        assert c.get("/api/companies").json()["total"] == 3                      # hidden from everyday views
        arch = c.get("/api/companies?status=archive").json()
        assert [r["id"] for r in arch["rows"]] == ["OLDCO000001"] and arch["rows"][0]["status"] == "archive"
        meta = c.get("/api/meta").json()
        assert meta["companies"] == 3 and meta["archived"] == 1 and meta["archived_auto"] == 1
        assert meta["by_state"] == {"VA": 2, "MD": 1}
        # a banker's designation overrides the automatic archive
        con.execute("INSERT INTO relationships (company_id, status) VALUES ('OLDCO000001', 'uqp')")
        con.commit()
        assert c.get("/api/companies").json()["total"] == 4
        assert c.get("/api/meta").json()["archived"] == 0


def test_migration_sets_active3(env):
    """A database created before active3 existed gets the column filled in on connect."""
    from pipeline import db
    con = env
    con.execute("UPDATE companies SET active3 = 1")
    con.execute("DELETE FROM meta WHERE key = 'active3_v'")
    con.commit()
    con2 = db.connect()
    assert con2.execute("SELECT active3 FROM companies WHERE id='OLDCO000001'").fetchone()[0] == 0
