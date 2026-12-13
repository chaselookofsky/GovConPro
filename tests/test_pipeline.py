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
              "highly_compensated_officer_1_name", "recipient_doing_business_as_name"]
SUB_COLS = ["subawardee_uei", "subawardee_duns", "subawardee_name", "subaward_amount", "prime_award_amount",
            "prime_award_unique_key", "subaward_number", "subaward_action_date", "subaward_action_date_fiscal_year",
            "prime_awardee_parent_name", "prime_awardee_name", "subawardee_business_types", "subawardee_parent_uei",
            "subawardee_parent_duns", "subawardee_parent_name", "subawardee_address_line_1", "subawardee_city_name",
            "subawardee_state_code", "subawardee_zip_code", "subawardee_dba_name"]


def prime(uei, name, amt, parent="", parent_name="", zip_="22102", date="2025-03-01", fy="2025", small="S", officer="", dba=""):
    return {"recipient_uei": uei, "recipient_name": name, "federal_action_obligation": amt, "action_date_fiscal_year": fy,
            "naics_code": "541512", "naics_description": "COMPUTER SYSTEMS DESIGN SERVICES", "awarding_agency_name": "DEPARTMENT OF DEFENSE",
            "action_date": date, "recipient_parent_uei": parent, "recipient_parent_name": parent_name,
            "recipient_address_line_1": "1 MAIN ST", "recipient_city_name": "MCLEAN", "recipient_state_code": "VA",
            "recipient_zip_4_code": zip_ + "1234", "contracting_officers_determination_of_business_size_code": small,
            "woman_owned_business": "t", "c8a_program_participant": "f", "highly_compensated_officer_1_name": officer,
            "recipient_doing_business_as_name": dba}


def sub(uei, name, amt, prime_amt="1000000", num="S1", date="2025-05-01", dba=""):
    return {"subawardee_uei": uei, "subawardee_name": name, "subaward_amount": amt, "prime_award_amount": prime_amt,
            "prime_award_unique_key": "K1", "subaward_number": num, "subaward_action_date": date,
            "subaward_action_date_fiscal_year": "2025", "prime_awardee_parent_name": "BIG PRIME INC",
            "subawardee_business_types": "FOR-PROFIT ORGANIZATION,SERVICE DISABLED VETERAN OWNED",
            "subawardee_address_line_1": "9 SIDE ST", "subawardee_city_name": "ROCKVILLE", "subawardee_state_code": "MD",
            "subawardee_zip_code": "20850", "subawardee_dba_name": dba}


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
        prime("PARENT00001", "ACME HOLDINGS INC", "500000", parent="PARENT00001", parent_name="ACME HOLDINGS INC", officer="Jane  Doe",
              dba="ACME  DEFENSE GROUP", date="2025-01-01"),
        prime("PARENT00001", "ACME HOLDINGS INC", "1", parent="PARENT00001", parent_name="ACME HOLDINGS INC", dba="N/A",
              date="2025-06-01"),  # newer record with a junk DBA must not wipe the real one
        prime("CHILD000001", "ACME FEDERAL LLC", "250000", parent="PARENT00001", parent_name="ACME HOLDINGS INC", zip_="20001"),
        prime("CHILD000001", "ACME FEDERAL LLC", "-50000", parent="PARENT00001", parent_name="ACME HOLDINGS INC", zip_="20001"),
        prime("SOLO0000001", "SOLO CO", "100", fy="2024", date="2024-02-01", dba="Solo Co."),  # same as legal name
        prime("", "MISCELLANEOUS FOREIGN AWARDEES", "9999999"),
    ], [
        sub("SUBONLY0001", "TINY SUB LLC", "40000", dba="TINY TECH"),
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
    assert acme["rev_latest"] == pytest.approx(700001)
    assert acme["dba"] == "ACME DEFENSE GROUP"
    assert acme["n_locations"] == 2 and acme["hq_inferred"] == 0 and acme["zip"] == "22102"
    assert acme["woman"] == 1 and acme["small"] == 1
    assert acme["lat"] is not None
    subco = dict(con.execute("SELECT * FROM companies WHERE id='SUBONLY0001'").fetchone())
    assert subco["sub_latest"] == pytest.approx(40000) and subco["prime_latest"] == 0
    assert subco["sdvosb"] == 1 and subco["state"] == "MD" and subco["dba"] == "TINY TECH"
    assert con.execute("SELECT prime_name FROM company_primes WHERE id='SUBONLY0001'").fetchone()[0] == "BIG PRIME INC"
    assert con.execute("SELECT COUNT(*) FROM companies WHERE name LIKE 'MISC%'").fetchone()[0] == 0
    assert con.execute("SELECT name FROM officers").fetchone()[0] == "Jane Doe"
    solo = dict(con.execute("SELECT * FROM companies WHERE id='SOLO0000001'").fetchone())
    assert solo["rev_latest"] == 0 and solo["rev_prior"] == 100 and solo["dba"] == ""


def test_reload_replaces_file(env):
    from pipeline import load
    con = env
    load.load_pending(con, force=True)
    assert con.execute("SELECT SUM(amount) FROM agg_prime WHERE uei='PARENT00001'").fetchone()[0] == 500001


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
        dba = c.get("/api/companies?q=defense").json()["rows"]  # search finds the DBA name
        assert [x["id"] for x in dba] == ["PARENT00001"] and dba[0]["dba"] == "ACME DEFENSE GROUP"
        assert "ACME DEFENSE GROUP" in c.get("/api/export.csv").text
        assert c.get("/api/map").json()[0][7] in ("ACME DEFENSE GROUP", None, "TINY TECH")
        d = c.get("/api/companies/PARENT00001").json()
        assert len(d["locations"]) == 2 and d["years"][0]["fy"] == 2025
        assert "ACME HOLDINGS INC" in c.get("/api/export.csv").text
        assert len(c.get("/api/map").json()) == 3


def test_migration_adds_dba_and_triggers_refresh(tmp_path):
    """An existing database from before DBA support gets the columns and a prompt refresh."""
    import sqlite3
    from pipeline import db
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE recipients (uei TEXT PRIMARY KEY, name TEXT);"
                      "CREATE TABLE companies (id TEXT PRIMARY KEY, name TEXT);"
                      "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
                      "INSERT INTO meta VALUES ('last_refresh', '2026-12-10T00:00:00+00:00');")
    old.commit(); old.close()
    con = db.connect(path)
    assert "dba" in {r[1] for r in con.execute("PRAGMA table_info(recipients)")}
    assert "dba" in {r[1] for r in con.execute("PRAGMA table_info(companies)")}
    assert db.get_meta(con, "last_refresh") is None
    db.set_meta(con, "last_refresh", "x")
    con.close()
    assert db.get_meta(db.connect(path), "last_refresh") == "x"  # only once
