"""Bankers, relationship designations and custom lists.

These tables hold the bankers' own work, keyed by company id (the parent UEI), so they survive
every data rebuild. All the rules live here so the API and the tests share them.
"""
import re
from datetime import datetime, timezone

# Order matters: it is the order the app shows them in.
STATUSES = {
    "uqp": "UQP",
    "prospect": "Prospect",
    "client": "Client",
    "former": "Former Client",
    "archive": "Archive",
}
DEFAULT_STATUS = "uqp"  # every company is UQP until someone designates it otherwise
NOTE_REQUIRED = {
    "former": "Add a note saying why they left.",
    "archive": "Add a note saying why this company is being archived.",
}
OWNER_REQUIRED = {"prospect": "A prospect must be assigned to an account owner."}


class RuleError(ValueError):
    """A designation that breaks one of the rules; the message is shown to the banker."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------- bankers ----------
def bankers(con, include_inactive=False):
    q = "SELECT id, name, email, active FROM bankers" + ("" if include_inactive else " WHERE active=1") + " ORDER BY name"
    return [dict(r) for r in con.execute(q)]


def banker(con, banker_id):
    if banker_id in (None, ""):
        return None
    try:
        banker_id = int(banker_id)
    except (TypeError, ValueError):
        return None
    r = con.execute("SELECT id, name, email, active FROM bankers WHERE id=?", (banker_id,)).fetchone()
    return dict(r) if r else None


def add_banker(con, name, email=""):
    name = (name or "").strip()
    if not name:
        raise RuleError("Enter the banker's name.")
    if con.execute("SELECT 1 FROM bankers WHERE active=1 AND lower(name)=lower(?)", (name,)).fetchone():
        raise RuleError(f"There is already a banker named {name}.")
    cur = con.execute("INSERT INTO bankers (name, email, active, created_at) VALUES (?, ?, 1, ?)",
                      (name, (email or "").strip(), _now()))
    con.commit()
    return banker(con, cur.lastrowid)


def update_banker(con, banker_id, name=None, email=None, active=None):
    b = banker(con, banker_id)
    if not b:
        raise RuleError("That banker doesn't exist.")
    if name is not None:
        name = name.strip()
        if not name:
            raise RuleError("Enter the banker's name.")
        b["name"] = name
    if email is not None:
        b["email"] = email.strip()
    if active is not None:
        if not active:
            n = con.execute("SELECT COUNT(*) FROM relationships WHERE owner_id=? AND status='prospect'", (b["id"],)).fetchone()[0]
            if n:
                raise RuleError(f"{b['name']} still owns {n} prospect{'s' if n != 1 else ''}. Reassign them first.")
        b["active"] = 1 if active else 0
    con.execute("UPDATE bankers SET name=?, email=?, active=? WHERE id=?", (b["name"], b["email"], b["active"], b["id"]))
    con.commit()
    return b


# ---------- relationship designation ----------
def relationship(con, company_id):
    """The company's designation, or None when it is still the default (UQP, no owner)."""
    r = con.execute("""SELECT r.status, r.owner_id, r.note, r.updated_at, b.name owner_name, u.name updated_by_name
                       FROM relationships r LEFT JOIN bankers b ON b.id = r.owner_id
                       LEFT JOIN bankers u ON u.id = r.updated_by WHERE r.company_id=?""", (company_id,)).fetchone()
    return dict(r) if r else None


def history(con, company_id, limit=25):
    return [dict(r) for r in con.execute(
        """SELECT h.status, h.note, h.changed_at, b.name owner_name, u.name changed_by_name
           FROM relationship_history h LEFT JOIN bankers b ON b.id = h.owner_id LEFT JOIN bankers u ON u.id = h.changed_by
           WHERE h.company_id=? ORDER BY h.id DESC LIMIT ?""", (company_id, limit))]


def set_relationship(con, company_id, status, owner_id=None, note="", changed_by=None):
    """Apply a designation, enforcing the rules. status None/'' clears it."""
    status = (status or "").strip().lower() or None
    note = (note or "").strip()
    owner = banker(con, owner_id) if owner_id not in (None, "") else None
    if owner_id not in (None, "") and (not owner or not owner["active"]):
        raise RuleError("Pick an account owner from the list of bankers.")
    if status is not None and status not in STATUSES:
        raise RuleError("Unknown relationship designation.")
    if status in NOTE_REQUIRED and not note:
        raise RuleError(NOTE_REQUIRED[status])
    if status in OWNER_REQUIRED and not owner:
        raise RuleError(OWNER_REQUIRED[status])
    owner_id = owner["id"] if owner else None
    now = _now()
    if status is None:
        con.execute("DELETE FROM relationships WHERE company_id=?", (company_id,))
    else:
        con.execute("""INSERT INTO relationships (company_id, status, owner_id, note, updated_at, updated_by)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(company_id) DO UPDATE SET status=excluded.status, owner_id=excluded.owner_id,
                       note=excluded.note, updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
                    (company_id, status, owner_id, note, now, changed_by))
    con.execute("""INSERT INTO relationship_history (company_id, status, owner_id, note, changed_at, changed_by)
                   VALUES (?, ?, ?, ?, ?, ?)""", (company_id, status, owner_id, note, now, changed_by))
    con.commit()
    return relationship(con, company_id)


# ---------- website and LinkedIn ----------
def _url(v, must_contain=None, label="address"):
    v = (v or "").strip()
    if not v:
        return ""
    if not re.match(r"^https?://", v, re.I):
        v = "https://" + v
    host = re.match(r"^https?://([^/?#\s]+)", v, re.I)
    if not host or "." not in host.group(1) or " " in v:
        raise RuleError(f"That doesn't look like a web {label}.")
    if must_contain and must_contain not in host.group(1).lower():
        raise RuleError("Paste a linkedin.com address, e.g. https://www.linkedin.com/company/acme")
    return v


def links(con, company_id):
    r = con.execute("""SELECT l.website, l.linkedin, l.updated_at, b.name updated_by_name FROM company_links l
                       LEFT JOIN bankers b ON b.id = l.updated_by WHERE company_id=?""", (company_id,)).fetchone()
    return dict(r) if r else {"website": "", "linkedin": ""}


def set_links(con, company_id, website=None, linkedin=None, changed_by=None):
    cur = links(con, company_id)
    website = cur.get("website") or "" if website is None else _url(website, label="site address")
    linkedin = cur.get("linkedin") or "" if linkedin is None else _url(linkedin, "linkedin.com")
    con.execute("""INSERT INTO company_links (company_id, website, linkedin, updated_at, updated_by) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(company_id) DO UPDATE SET website=excluded.website, linkedin=excluded.linkedin,
                   updated_at=excluded.updated_at, updated_by=excluded.updated_by""",
                (company_id, website, linkedin, _now(), changed_by))
    con.commit()
    return links(con, company_id)


# ---------- custom lists ----------
def lists(con, company_id=None):
    rows = con.execute("""SELECT l.id, l.name, l.created_at, b.name created_by_name,
                              (SELECT COUNT(*) FROM list_items i WHERE i.list_id = l.id) n
                          FROM lists l LEFT JOIN bankers b ON b.id = l.created_by ORDER BY lower(l.name)""").fetchall()
    out = [dict(r) for r in rows]
    if company_id is not None:
        member = {r[0] for r in con.execute("SELECT list_id FROM list_items WHERE company_id=?", (company_id,))}
        for l in out:
            l["has"] = l["id"] in member
    return out


def get_list(con, list_id):
    r = con.execute("SELECT id, name FROM lists WHERE id=?", (list_id,)).fetchone()
    if not r:
        raise RuleError("That list doesn't exist.")
    return dict(r)


def create_list(con, name, created_by=None):
    name = (name or "").strip()
    if not name:
        raise RuleError("Give the list a name.")
    if con.execute("SELECT 1 FROM lists WHERE lower(name)=lower(?)", (name,)).fetchone():
        raise RuleError(f"There is already a list called {name}.")
    cur = con.execute("INSERT INTO lists (name, created_by, created_at) VALUES (?, ?, ?)", (name, created_by, _now()))
    con.commit()
    return get_list(con, cur.lastrowid)


def rename_list(con, list_id, name):
    get_list(con, list_id)
    name = (name or "").strip()
    if not name:
        raise RuleError("Give the list a name.")
    if con.execute("SELECT 1 FROM lists WHERE lower(name)=lower(?) AND id<>?", (name, list_id)).fetchone():
        raise RuleError(f"There is already a list called {name}.")
    con.execute("UPDATE lists SET name=? WHERE id=?", (name, list_id))
    con.commit()
    return get_list(con, list_id)


def delete_list(con, list_id):
    get_list(con, list_id)
    con.execute("DELETE FROM list_items WHERE list_id=?", (list_id,))
    con.execute("DELETE FROM lists WHERE id=?", (list_id,))
    con.commit()


def add_to_list(con, list_id, company_ids, added_by=None):
    get_list(con, list_id)
    now = _now()
    con.executemany("INSERT OR IGNORE INTO list_items (list_id, company_id, added_at, added_by) VALUES (?, ?, ?, ?)",
                    [(list_id, c, now, added_by) for c in company_ids])
    con.commit()


def remove_from_list(con, list_id, company_id):
    con.execute("DELETE FROM list_items WHERE list_id=? AND company_id=?", (list_id, company_id))
    con.commit()
