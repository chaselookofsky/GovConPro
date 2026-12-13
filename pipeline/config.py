"""Shared settings for the data pipeline and the web app."""
import os
from datetime import date
from pathlib import Path

DATA_DIR = Path(os.environ.get("GOVCON_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
RAW_DIR = DATA_DIR / "raw"
DB_FILE = Path(os.environ.get("GOVCON_DB_FILE", DATA_DIR / "govcon.sqlite"))

# States to load. Prototype starts with DC, MD and VA; the full list is:
# ME NH VT MA RI CT NY NJ PA DE MD DC VA WV NC SC GA FL AL TX
ALL_STATES = "ME NH VT MA RI CT NY NJ PA DE MD DC VA WV NC SC GA FL AL TX".split()
STATES = [s.strip().upper() for s in os.environ.get("GOVCON_STATES", "DC,MD,VA").split(",") if s.strip()]

# Prime contract data starts in FY2001 (2000-10-01). Subaward reporting starts around FY2010.
FIRST_FY = int(os.environ.get("GOVCON_FIRST_FY", "2001"))


def current_fy(today: date | None = None) -> int:
    today = today or date.today()
    return today.year + 1 if today.month >= 10 else today.year


USASPENDING_API = "https://api.usaspending.gov/api/v2"
SAM_API = "https://api.sam.gov/entity-information/v3/entities"
SAM_API_KEY = os.environ.get("SAM_API_KEY", "")

# Companies at or above this many federal dollars in their best fiscal year are tagged "large".
TARGET_MAX_REVENUE = 2_000_000_000
