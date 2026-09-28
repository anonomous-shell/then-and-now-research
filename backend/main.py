"""
Then & Now media research tool - web application.

    cd backend
    python main.py            # http://127.0.0.1:5000

Set HOST=0.0.0.0 in .env to let every editor on the network use one
central instance (shared projects, cache and research history).
"""

import os
from datetime import timedelta

import requests
from flask import (
    Flask, Response, abort, jsonify, redirect, render_template, request, session, url_for
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename

import auth
import db
import pipeline
import projects
from config import BASE_DIR, HOST, PORT, SECRET_KEY, SECURE_COOKIES, UPLOAD_DIR, llm_available
from parser.script_parser import extract_text_from_pdf
from research.query_templates import CATEGORIES, category_label
from search.searxng_client import instance_engines, unreachable_reason
from search.sources import SOURCES, SOURCES_BY_ID, get_source_site
from verification import face
from verification.duplicate_detection import normalize_url
from verification.fingerprints import USER_AGENT


app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static")
)

app.config["SECRET_KEY"] = SECRET_KEY
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024

# Editors stay signed in for 30 days. SameSite=Lax keeps other sites
# from submitting forms with an editor's session.
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SECURE"] = SECURE_COOKIES

# Behind Railway's (or any) HTTPS proxy: trust its client address and scheme.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

os.makedirs(UPLOAD_DIR, exist_ok=True)


# --------------------------------------------------
# SHARED CONTEXT
# --------------------------------------------------

def current_editor():
    return session.get("editor", "")


def current_editor_row():
    return auth.get_editor(current_editor()) if current_editor() else None


# Pages anyone may open without signing in.
PUBLIC_ENDPOINTS = {"login", "setup", "healthz", "static"}


@app.before_request
def require_login():

    if request.endpoint in PUBLIC_ENDPOINTS:
        return None

    editor = current_editor_row()

    # Signed out, or the account was removed / deactivated since.
    if not editor or not editor["active"] or not editor["password_hash"]:

        session.clear()

        if request.path.startswith("/api/"):
            return jsonify({"error": "signed out"}), 401

        if not auth.has_accounts():
            return redirect(url_for("setup"))

        return redirect(url_for("login", next=request.full_path))

    return None


def require_admin():

    editor = current_editor_row()

    if not editor or not editor["is_admin"]:
        abort(403)


@app.context_processor
def inject_globals():

    editor = current_editor_row() if current_editor() else None

    return {
        "editor": current_editor(),
        "is_admin": bool(editor and editor["is_admin"]),
        "sources_by_id": SOURCES_BY_ID,
        "category_label": category_label,
        "site_of": get_source_site,
        "llm_available": llm_available()
    }


def settings_context(settings):
    """Source rows (priority order) for the settings form partial."""

    engines = instance_engines() or {}

    rows = []

    for entry in settings["sources"]:

        source = SOURCES_BY_ID[entry["id"]]

        engine = engines.get(source.engine)

        rows.append({
            "source": source,
            "enabled": entry["enabled"],
            "available": bool(engine and engine["enabled"]) if engines else None
        })

    return rows


def get_project_or_404(project_id):

    project = projects.get_project(project_id)

    if not project:
        abort(404)

    return project


# --------------------------------------------------
# EDITOR / DASHBOARD
# --------------------------------------------------

@app.route("/")
def home():
    return render_template("index.html", projects=projects.list_projects())


# --------------------------------------------------
# SIGN-IN / ACCOUNTS
# --------------------------------------------------

def safe_next(target):
    """Only redirect back to a page on this site."""

    if target and target.startswith("/") and not target.startswith("//"):
        return target

    return url_for("home")


def sign_in(name):
    session.clear()
    session.permanent = True
    session["editor"] = name


@app.route("/healthz")
def healthz():
    return {"ok": True}


@app.route("/login", methods=["GET", "POST"])
def login():

    if not auth.has_accounts():
        return redirect(url_for("setup"))

    error = None

    if request.method == "POST":

        address = request.remote_addr or ""

        if auth.throttled(address):
            error = "Too many failed attempts. Wait 15 minutes and try again."
        else:
            editor = auth.authenticate(request.form.get("name"), request.form.get("password"))

            if editor:
                sign_in(editor["name"])
                return redirect(safe_next(request.form.get("next")))

            auth.record_failure(address)
            error = "Wrong name or password."

    return render_template(
        "login.html", error=error,
        next=request.args.get("next") or request.form.get("next", "")
    )


@app.route("/setup", methods=["GET", "POST"])
def setup():
    """First run only: create the admin account."""

    if auth.has_accounts():
        return redirect(url_for("login"))

    error = None

    if request.method == "POST":

        name = (request.form.get("name") or "").strip()
        password = request.form.get("password") or ""

        error = auth.validate_new(name, password)

        if not error and password != request.form.get("confirm"):
            error = "The passwords don't match."

        if not error:
            auth.save_account(name, password, is_admin=True)
            sign_in(name)
            return redirect(url_for("team"))

    return render_template("setup.html", error=error)


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/account", methods=["POST"])
def change_password():

    editor = current_editor_row()

    if not auth.authenticate(editor["name"], request.form.get("current")):
        return redirect(url_for("settings_page", pw="wrong"))

    new = request.form.get("password") or ""

    if auth.validate_new(editor["name"], new) or new != request.form.get("confirm"):
        return redirect(url_for("settings_page", pw="invalid"))

    auth.set_password(editor["name"], new)

    return redirect(url_for("settings_page", pw="changed"))


@app.route("/team", methods=["GET", "POST"])
def team():
    """Admin: add editors, reset passwords, remove access."""

    require_admin()

    message = error = None

    if request.method == "POST":

        action = request.form.get("action")
        name = (request.form.get("name") or "").strip()
        password = request.form.get("password") or ""

        target = auth.get_editor(name)

        if action == "add":

            error = auth.validate_new(name, password)

            if not error and target and target["password_hash"]:
                error = f"{name} already has an account. Use Reset password instead."

            if not error:
                auth.save_account(name, password, is_admin=request.form.get("is_admin") == "on")
                message = f"Account created for {name}. Send them the address and their password."

        elif not target:
            error = "Unknown editor."

        elif action == "reset":

            error = auth.validate_new(name, password)

            if not error:
                auth.set_password(name, password)
                message = f"Password reset for {name}."

        elif action in {"deactivate", "activate", "make_admin", "remove_admin"}:

            losing_admin = action in {"deactivate", "remove_admin"} and target["is_admin"]

            if losing_admin and auth.active_admin_count() <= 1:
                error = "There must always be at least one active admin."
            else:
                auth.set_flags(
                    name,
                    active={"deactivate": False, "activate": True}.get(action),
                    is_admin={"make_admin": True, "remove_admin": False}.get(action)
                )
                message = f"Updated {name}."

    return render_template("team.html", editors=auth.list_editors(), message=message, error=error)


# --------------------------------------------------
# NEW PROJECT
# --------------------------------------------------

@app.route("/projects/new")
def new_project():

    settings = projects.default_settings(projects.editor_settings(current_editor()))

    return render_template(
        "new_project.html",
        settings=settings,
        source_rows=settings_context(settings),
        mode=request.args.get("mode", "script")
    )


def read_script(form, files):
    """Script text from an uploaded PDF / TXT file or the paste box."""

    upload = files.get("script")

    if upload and upload.filename:

        filename = secure_filename(upload.filename) or "script"
        path = os.path.join(UPLOAD_DIR, filename)

        upload.save(path)

        if filename.lower().endswith(".pdf"):
            return extract_text_from_pdf(path)

        with open(path, encoding="utf-8", errors="replace") as file:
            return file.read()

    return (form.get("script_text") or "").strip()


@app.route("/projects", methods=["POST"])
def create_project():

    editor = current_editor()

    settings = projects.settings_from_form(
        request.form, projects.default_settings(projects.editor_settings(editor))
    )

    projects.save_editor_settings(editor, settings)

    mode = "manual" if request.form.get("mode") == "manual" else "script"

    name = request.form.get("name", "")

    if mode == "manual":

        query = (request.form.get("query") or "").strip()

        if not query:
            return render_error("Enter something to search for.", 400)

        project_id = projects.create_project(name or query, "manual", settings, editor)

        _, intent_id = projects.add_manual_search(project_id, query, request.form.get("person", ""))

        job_id = pipeline.start_job(project_id, editor, intent_ids={intent_id})

        return redirect(url_for("job_page", job_id=job_id))

    text = read_script(request.form, request.files)

    if not text:
        return render_error("Upload a script PDF / text file or paste the script.", 400)

    project_id = projects.create_project(name, "script", settings, editor, script_text=text)

    cast_count = projects.analyze_script(project_id, text)

    if not name:
        project = projects.get_project(project_id)
        db.execute(
            "UPDATE projects SET name = ? WHERE id = ?",
            (project["production_title"] or "Untitled script", project_id)
        )

    return redirect(url_for("plan_page", project_id=project_id, found=cast_count))


def render_error(message, status=400):
    return render_template("error.html", message=message), status


# --------------------------------------------------
# PROJECT PAGES
# --------------------------------------------------

@app.route("/projects/<int:project_id>")
def project_page(project_id):

    project = get_project_or_404(project_id)

    if project["mode"] == "script" and project["status"] != "ready":
        return redirect(url_for("plan_page", project_id=project_id))

    return redirect(url_for("results_page", project_id=project_id))


@app.route("/projects/<int:project_id>/plan")
def plan_page(project_id):

    project = get_project_or_404(project_id)

    cast = projects.load_plan(project_id)

    sources = [s for s in project["settings"]["sources"] if s["enabled"]]

    query_count = sum(
        len([q for q in intent["accepted"] if q["enabled"]])
        for member in cast if member["enabled"]
        for intent in member["intents"] if intent["enabled"]
    )

    return render_template(
        "plan.html",
        project=project,
        cast=cast,
        settings=project["settings"],
        source_rows=settings_context(project["settings"]),
        query_count=query_count,
        request_count=query_count * len(sources),
        job=pipeline.active_job(project_id),
        found=request.args.get("found")
    )


@app.route("/projects/<int:project_id>/plan", methods=["POST"])
def save_plan(project_id):

    project = get_project_or_404(project_id)

    form = request.form
    action = form.get("action", "save")

    # ---------- settings ----------
    settings = projects.settings_from_form(form, project["settings"])
    projects.update_settings(project_id, settings)
    projects.save_editor_settings(current_editor(), settings)

    if form.get("production_title") is not None:
        db.execute(
            "UPDATE projects SET production_title = ?, name = ? WHERE id = ?",
            (form.get("production_title").strip(), form.get("name") or project["name"], project_id)
        )

    if action == "reanalyze":
        projects.analyze_script(project_id, project["script_text"] or "")
        return redirect(url_for("plan_page", project_id=project_id))

    # ---------- toggles ----------
    cast = projects.load_plan(project_id)

    for member in cast:

        db.execute(
            "UPDATE cast_members SET enabled = ? WHERE id = ?",
            (int(form.get(f"cast_{member['id']}") == "on"), member["id"])
        )

        for intent in member["intents"]:

            db.execute(
                "UPDATE intents SET enabled = ? WHERE id = ?",
                (int(form.get(f"intent_{intent['id']}") == "on"), intent["id"])
            )

            for query in intent["accepted"]:
                db.execute(
                    "UPDATE queries SET enabled = ? WHERE id = ?",
                    (int(form.get(f"query_{query['id']}") == "on"), query["id"])
                )

            custom = form.get(f"custom_{intent['id']}")

            if custom and custom.strip():
                projects.add_custom_query(intent["id"], custom)

    if action == "start":

        job_id = pipeline.start_job(
            project_id, current_editor(), refresh=form.get("refresh") == "on"
        )

        return redirect(url_for("job_page", job_id=job_id))

    return redirect(url_for("plan_page", project_id=project_id))


@app.route("/projects/<int:project_id>/delete", methods=["POST"])
def delete_project(project_id):

    get_project_or_404(project_id)

    projects.delete_project(project_id)

    return redirect(url_for("home"))


# --------------------------------------------------
# JOBS
# --------------------------------------------------

def job_json(job):

    return {
        "id": job["id"],
        "project_id": job["project_id"],
        "status": job["status"],
        "phase": job["phase"],
        "done": job["done"],
        "total": job["total"],
        "message": job["message"],
        "results_url": url_for("results_page", project_id=job["project_id"])
    }


@app.route("/jobs/<int:job_id>")
def job_page(job_id):

    job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    if not job:
        abort(404)

    job = pipeline.check_job(job)

    return render_template("job.html", job=job_json(job), project=projects.get_project(job["project_id"]))


@app.route("/jobs/<int:job_id>/retry", methods=["POST"])
def retry_job(job_id):
    """Run the project again; searches that already finished come from the cache."""

    job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    if not job:
        abort(404)

    new_job = pipeline.start_job(job["project_id"], current_editor())

    return redirect(url_for("job_page", job_id=new_job))


@app.route("/api/jobs/<int:job_id>")
def job_status(job_id):

    job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    if not job:
        abort(404)

    return jsonify(job_json(pipeline.check_job(job)))


# --------------------------------------------------
# RESULTS
# --------------------------------------------------

@app.route("/projects/<int:project_id>/results")
def results_page(project_id):

    project = get_project_or_404(project_id)

    cast = projects.load_plan(project_id)

    if not cast:
        return redirect(url_for("plan_page", project_id=project_id))

    totals = {
        row["cast_member_id"]: row["n"]
        for row in db.query(
            "SELECT cast_member_id, COUNT(*) AS n FROM results "
            "WHERE project_id = ? AND is_primary = 1 AND hidden_reason IS NULL GROUP BY cast_member_id",
            (project_id,)
        )
    }

    try:
        selected_id = int(request.args.get("cast", 0))
    except ValueError:
        selected_id = 0

    member = next((m for m in cast if m["id"] == selected_id), None) or cast[0]

    cards = pipeline.load_results(project_id, member["id"])
    counts = pipeline.intent_counts(member["id"])

    # Categories in display order, intents inside them.
    categories = {}

    for intent in member["intents"]:

        if not intent["enabled"] and intent["id"] not in cards:
            continue

        categories.setdefault(intent["category"], []).append(intent)

    # The editor's own searches: newest first.
    if "manual" in categories:
        categories["manual"].reverse()

    ordered = sorted(categories.items(), key=lambda item: CATEGORIES.get(item[0], {}).get("order", 99))

    # The image-purpose bar: only purposes this cast member's research
    # actually has, with the unique, valid photos found for each (after
    # identity and duplicate checks, same numbers as each section shows).
    purposes = [
        {
            "id": category,
            "label": category_label(category),
            "count": sum(counts.get(intent["id"], {}).get("unique_count") or 0 for intent in intents)
        }
        for category, intents in ordered
    ]

    added = request.args.get("added", type=int)
    added_intent = next((i for i in member["intents"] if i["id"] == added), None)

    return render_template(
        "results.html",
        project=project,
        cast=cast,
        member=member,
        totals=totals,
        categories=ordered,
        purposes=purposes,
        cards=cards,
        counts=counts,
        source_order=[s["id"] for s in project["settings"]["sources"] if s["enabled"]],
        job=pipeline.active_job(project_id),
        group_by=request.args.get("group", "source"),
        added_intent=added_intent
    )


@app.route("/projects/<int:project_id>/manual", methods=["POST"])
def manual_search(project_id):

    get_project_or_404(project_id)

    query = (request.form.get("query") or "").strip()

    if not query:
        return redirect(request.referrer or url_for("results_page", project_id=project_id))

    cast_member_id = request.form.get("cast_member_id", type=int)

    member_id, intent_id = projects.add_manual_search(
        project_id, query, request.form.get("person", ""), cast_member_id
    )

    job_id = pipeline.start_job(project_id, current_editor(), intent_ids={intent_id})

    return redirect(url_for("job_page", job_id=job_id, cast=member_id, added=intent_id))


@app.route("/projects/<int:project_id>/refresh", methods=["POST"])
def refresh_search(project_id):
    """Search again, ignoring cached results (for fresh "now" photos)."""

    get_project_or_404(project_id)

    intent_ids = {int(i) for i in request.form.getlist("intent_id") if i.isdigit()} or None
    cast_ids = {int(i) for i in request.form.getlist("cast_member_id") if i.isdigit()} or None

    job_id = pipeline.start_job(
        project_id, current_editor(), refresh=True,
        cast_member_ids=cast_ids, intent_ids=intent_ids
    )

    return redirect(url_for("job_page", job_id=job_id))


@app.route("/api/feedback", methods=["POST"])
def feedback():
    """Toggle an editor verdict (selected / useful / not_useful) on a photograph."""

    data = request.get_json(force=True, silent=True) or {}

    verdict = data.get("verdict")

    if verdict not in {"selected", "useful", "not_useful"}:
        abort(400)

    result = db.query_one(
        "SELECT r.*, i.category FROM results r JOIN intents i ON i.id = r.intent_id WHERE r.id = ?",
        (data.get("result_id"),)
    )

    if not result:
        abort(404)

    image_key = normalize_url(result["image_url"])
    editor = current_editor()

    # Every query / source that found this photograph gets the credit.
    found_by = [
        {"template_id": row["template_id"], "query": row["text"], "source_id": row["source_id"]}
        for row in db.query(
            """
            SELECT DISTINCT q.template_id, q.text, r.source_id
            FROM results r JOIN queries q ON q.id = r.query_id
            WHERE r.intent_id = ? AND r.group_key = ?
            """,
            (result["intent_id"], result["group_key"])
        )
    ]

    existing = db.query_one(
        "SELECT id FROM feedback WHERE project_id = ? AND image_key = ? AND intent_id = ? "
        "AND editor = ? AND verdict = ?",
        (result["project_id"], image_key, result["intent_id"], editor, verdict)
    )

    if existing:
        db.execute("DELETE FROM feedback WHERE id = ?", (existing["id"],))
        active = False
    else:
        # useful / not useful are mutually exclusive
        opposite = {"useful": "not_useful", "not_useful": "useful"}.get(verdict)

        if opposite:
            db.execute(
                "DELETE FROM feedback WHERE project_id = ? AND image_key = ? AND intent_id = ? "
                "AND editor = ? AND verdict = ?",
                (result["project_id"], image_key, result["intent_id"], editor, opposite)
            )

        db.insert(
            "feedback", project_id=result["project_id"], image_key=image_key,
            intent_id=result["intent_id"], category=result["category"],
            found_by=db.dumps(found_by), editor=editor, verdict=verdict, created_at=db.now()
        )
        active = True

    verdicts = [
        row["verdict"] for row in db.query(
            "SELECT DISTINCT verdict FROM feedback WHERE project_id = ? AND image_key = ? AND intent_id = ?",
            (result["project_id"], image_key, result["intent_id"])
        )
    ]

    return jsonify({"active": active, "verdicts": verdicts})


@app.route("/thumb")
def thumbnail_proxy():
    """
    Stream a thumbnail for sites that block hot-linking. Only URLs that
    are actual search results are served, and nothing is stored.
    """

    url = request.args.get("url", "")

    known = db.query_one(
        "SELECT 1 FROM results WHERE thumbnail_url = ? OR image_url = ? LIMIT 1", (url, url)
    )

    if not known or not url.startswith(("http://", "https://")):
        abort(404)

    try:
        upstream = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10, stream=True)
        upstream.raise_for_status()
    except requests.RequestException:
        abort(404)

    content_type = upstream.headers.get("Content-Type", "image/jpeg")

    if not content_type.startswith("image/"):
        abort(404)

    return Response(
        upstream.iter_content(16_384),
        content_type=content_type,
        headers={"Cache-Control": "private, max-age=86400"}
    )


# --------------------------------------------------
# QUERY LOG / INSIGHTS / SETTINGS
# --------------------------------------------------

@app.route("/projects/<int:project_id>/log")
def query_log(project_id):

    project = get_project_or_404(project_id)

    runs = db.query(
        """
        SELECT s.*, q.text AS query_text, q.template_id, i.category, i.label AS intent_label,
               i.goal, c.actor, j.id AS job_id, j.created_by, j.started_at AS job_started
        FROM search_runs s
        JOIN queries q ON q.id = s.query_id
        JOIN intents i ON i.id = q.intent_id
        JOIN cast_members c ON c.id = i.cast_member_id
        JOIN jobs j ON j.id = s.job_id
        WHERE c.project_id = ?
        ORDER BY s.id DESC
        LIMIT 3000
        """,
        (project_id,)
    )

    rejected = db.query(
        """
        SELECT q.text, q.reasons, i.category, i.label, c.actor
        FROM queries q
        JOIN intents i ON i.id = q.intent_id
        JOIN cast_members c ON c.id = i.cast_member_id
        WHERE c.project_id = ? AND q.status = 'rejected'
        ORDER BY c.position, i.position
        """,
        (project_id,)
    )

    return render_template("log.html", project=project, runs=runs, rejected=rejected)


@app.route("/insights")
def insights():
    """Which query formats produce images editors actually use, per source."""

    rows = {}

    for row in db.query("SELECT found_by, verdict, category FROM feedback"):

        for entry in db.loads(row["found_by"], []):

            key = (row["category"], entry.get("template_id"), entry.get("source_id"))

            item = rows.setdefault(key, {"selected": 0, "useful": 0, "not_useful": 0})
            item[row["verdict"]] += 1

    shown = {
        (row["category"], row["template_id"], row["source_id"]): row["n"]
        for row in db.query(
            """
            SELECT i.category, q.template_id, r.source_id, COUNT(*) AS n
            FROM results r JOIN queries q ON q.id = r.query_id JOIN intents i ON i.id = r.intent_id
            WHERE r.hidden_reason IS NULL
            GROUP BY i.category, q.template_id, r.source_id
            """
        )
    }

    table = []

    for key in set(rows) | set(shown):

        category, template_id, source_id = key

        item = rows.get(key, {"selected": 0, "useful": 0, "not_useful": 0})

        rated = item["useful"] + item["not_useful"] + item["selected"]
        good = item["useful"] + item["selected"]

        table.append({
            "category": category,
            "template_id": template_id or "",
            "source_id": source_id or "",
            "shown": shown.get(key, 0),
            **item,
            "rated": rated,
            "useful_rate": good / rated if rated else None
        })

    table.sort(key=lambda r: (r["category"] or "", -(r["useful_rate"] or -1), -r["shown"]))

    return render_template("insights.html", table=table)


@app.route("/settings", methods=["GET", "POST"])
def settings_page():

    editor = current_editor()

    if request.method == "POST":

        settings = projects.settings_from_form(
            request.form, projects.default_settings(projects.editor_settings(editor))
        )

        projects.save_editor_settings(editor, settings)

        return redirect(url_for("settings_page", saved=1))

    settings = projects.default_settings(projects.editor_settings(editor))

    engines = instance_engines()

    cache_stats = db.query_one(
        "SELECT COUNT(*) AS searches, MAX(fetched_at) AS latest FROM search_cache"
    )

    fingerprint_count = db.query_one("SELECT COUNT(*) AS n FROM fingerprints")["n"]

    return render_template(
        "settings.html",
        settings=settings,
        source_rows=settings_context(settings),
        searxng_ok=engines is not None,
        searxng_problem=None if engines is not None else unreachable_reason(),
        faces_ok=face.available(),
        cache_stats=cache_stats,
        fingerprint_count=fingerprint_count,
        all_sources=SOURCES,
        saved=request.args.get("saved")
    )


# --------------------------------------------------
# START
# --------------------------------------------------

db.init_db()
auth.bootstrap_admin()
pipeline.recover_interrupted_jobs()


if __name__ == "__main__":

    app.run(host=HOST, port=PORT, debug=False, threaded=True)
