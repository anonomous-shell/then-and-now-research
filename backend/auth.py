"""
Editor accounts: one password per editor, stored as a salted hash.

The first visit to a server with no accounts shows a "create the admin
account" form. On a hosted server the admin can instead be created from
ADMIN_USERNAME / ADMIN_PASSWORD, so nobody else can claim it first.
"""

import os
import threading
import time

from werkzeug.security import check_password_hash, generate_password_hash

import db


MIN_PASSWORD_LENGTH = 8

# Failed sign-ins allowed per address before a pause.
MAX_FAILURES = 10
FAILURE_WINDOW = 15 * 60

_failures = {}
_failures_lock = threading.Lock()


# --------------------------------------------------
# RESEARCH ACCESS
# --------------------------------------------------
#
# Which research modes an editor may use. A separate dimension from the
# admin role: admins can always use both modes (and keep every admin
# power whatever their stored setting), editors get what is stored.

RESEARCH_MODES = {
    "detailed": "Detailed Research",
    "then_now": "Then & Now Research"
}

RESEARCH_ACCESS = {
    "detailed": "Detailed Research Only",
    "then_now": "Then & Now Research Only",
    "both": "Both Research Modes"
}

DEFAULT_RESEARCH_ACCESS = "detailed"

_ACCESS_MODES = {
    "detailed": ("detailed",),
    "then_now": ("then_now",),
    "both": ("detailed", "then_now")
}


def allowed_modes(editor):
    """Research modes this editor row may use, in display order; () for none."""

    if not editor or not editor["active"] or not editor["password_hash"]:
        return ()

    if editor["is_admin"]:
        return _ACCESS_MODES["both"]

    # An unknown stored value grants nothing rather than guessing.
    return _ACCESS_MODES.get(editor["research_access"], ())


def can_use(editor, research_mode):
    return research_mode in allowed_modes(editor)


def set_research_access(name, access):

    if access not in RESEARCH_ACCESS:
        raise ValueError(f"unknown research access: {access}")

    db.execute("UPDATE editors SET research_access = ? WHERE name = ?", (access, name))


# --------------------------------------------------
# ACCOUNTS
# --------------------------------------------------

def get_editor(name):
    return db.query_one("SELECT * FROM editors WHERE name = ?", (name,))


def list_editors():
    return db.query("SELECT * FROM editors ORDER BY is_admin DESC, lower(name)")


def has_accounts():
    return db.query_one("SELECT 1 FROM editors WHERE password_hash IS NOT NULL LIMIT 1") is not None


def validate_new(name, password):
    """A reason the account can't be created as asked, or None."""

    if not name or len(name) > 60:
        return "Enter a name (up to 60 characters)."

    if len(password or "") < MIN_PASSWORD_LENGTH:
        return f"Passwords need at least {MIN_PASSWORD_LENGTH} characters."

    return None


def save_account(name, password, is_admin=False):
    """Create an editor, or set the password of an existing one."""

    db.execute(
        """
        INSERT INTO editors (name, settings_json, created_at, password_hash, is_admin, active)
        VALUES (?, '{}', ?, ?, ?, 1)
        ON CONFLICT(name) DO UPDATE SET
            password_hash = excluded.password_hash,
            is_admin = MAX(editors.is_admin, excluded.is_admin),
            active = 1
        """,
        (name, db.now(), generate_password_hash(password), int(is_admin))
    )


def set_password(name, password):
    db.execute(
        "UPDATE editors SET password_hash = ? WHERE name = ?",
        (generate_password_hash(password), name)
    )


def set_flags(name, active=None, is_admin=None):

    if active is not None:
        db.execute("UPDATE editors SET active = ? WHERE name = ?", (int(active), name))

    if is_admin is not None:
        db.execute("UPDATE editors SET is_admin = ? WHERE name = ?", (int(is_admin), name))


def active_admin_count():
    return db.query_one(
        "SELECT COUNT(*) AS n FROM editors WHERE is_admin = 1 AND active = 1 AND password_hash IS NOT NULL"
    )["n"]


def bootstrap_admin():
    """Create the admin from environment variables, if given and missing."""

    name = (os.getenv("ADMIN_USERNAME") or "").strip()
    password = os.getenv("ADMIN_PASSWORD") or ""

    if not name or not password:
        return

    existing = get_editor(name)

    if existing and existing["password_hash"]:
        return

    if validate_new(name, password) is None:
        save_account(name, password, is_admin=True)


# --------------------------------------------------
# SIGN-IN
# --------------------------------------------------

def throttled(address):

    now = time.time()

    with _failures_lock:
        recent = [t for t in _failures.get(address, []) if now - t < FAILURE_WINDOW]
        _failures[address] = recent

    return len(recent) >= MAX_FAILURES


def record_failure(address):

    with _failures_lock:
        _failures.setdefault(address, []).append(time.time())


def authenticate(name, password):
    """The editor row if the name and password match an active account."""

    editor = get_editor((name or "").strip())

    if not editor or not editor["password_hash"] or not editor["active"]:
        # Same work as a real check, so timing doesn't reveal valid names.
        check_password_hash(generate_password_hash("x"), password or "")
        return None

    if not check_password_hash(editor["password_hash"], password or ""):
        return None

    return editor
