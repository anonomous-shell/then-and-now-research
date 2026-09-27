"""
Research pipeline, run as a background job:

    queries x sources  ->  search (or reuse the cache)  ->  log every run
    ->  identity verification  ->  minimum size  ->  duplicate detection

Every source returns up to "images per source" results for every
query. Nothing is capped afterwards: all valid, unique candidates are
kept for the editor.
"""

import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

import db
from config import CURRENT_CACHE_DAYS
from projects import get_project
from research.query_templates import CATEGORIES
from search import cache
from search.searxng_client import EngineBlocked, SearxngUnavailable, instance_engines
from search.sources import enabled_sources, get_source_site
from verification import face, fingerprints, identity
from verification.duplicate_detection import group_duplicates, normalize_url


OFFLINE_SKIP = "skipped: SearXNG is offline"

_running = {}
_running_lock = threading.Lock()


# --------------------------------------------------
# JOBS
# --------------------------------------------------

def active_job(project_id):

    job = db.query_one(
        "SELECT * FROM jobs WHERE project_id = ? AND status IN ('queued', 'running') ORDER BY id DESC",
        (project_id,)
    )

    if job is None:
        return None

    job = check_job(job)

    return job if job["status"] in ("queued", "running") else None


def start_job(project_id, editor="", refresh=False, cast_member_ids=None, intent_ids=None):
    """Start researching a project (or part of it) in the background."""

    with _running_lock:

        existing = db.query_one(
            "SELECT id FROM jobs WHERE project_id = ? AND status IN ('queued', 'running') ORDER BY id DESC",
            (project_id,)
        )

        if existing and existing["id"] in _running and _running[existing["id"]].is_alive():
            return existing["id"]

        job_id = db.insert(
            "jobs",
            project_id=project_id,
            status="queued",
            phase="Starting",
            refresh=int(refresh),
            created_by=editor,
            started_at=db.now()
        )

        thread = threading.Thread(
            target=run_job,
            args=(job_id, cast_member_ids, intent_ids),
            name=f"research-job-{job_id}",
            daemon=True
        )

        _running[job_id] = thread

        # Started inside the lock so the watchdog never sees it unstarted.
        thread.start()

    return job_id


def update_job(job_id, **values):

    columns = ", ".join(f"{key} = ?" for key in values)

    db.execute(f"UPDATE jobs SET {columns} WHERE id = ?", (*values.values(), job_id))


def recover_interrupted_jobs():
    """Jobs that were running when the server stopped can never finish."""

    db.execute(
        "UPDATE jobs SET status = 'failed', message = 'Interrupted: the server restarted', "
        "finished_at = ? WHERE status IN ('queued', 'running')",
        (db.now(),)
    )


# --------------------------------------------------
# SCOPE
# --------------------------------------------------

def load_scope(project_id, cast_member_ids=None, intent_ids=None):
    """Enabled cast members -> enabled intents -> enabled accepted queries."""

    scope = []

    for member in db.query(
        "SELECT * FROM cast_members WHERE project_id = ? AND enabled = 1 ORDER BY position",
        (project_id,)
    ):

        if cast_member_ids and member["id"] not in cast_member_ids:
            continue

        for intent in db.query(
            "SELECT * FROM intents WHERE cast_member_id = ? AND enabled = 1 ORDER BY position",
            (member["id"],)
        ):

            if intent_ids and intent["id"] not in intent_ids:
                continue

            queries = db.query(
                "SELECT * FROM queries WHERE intent_id = ? AND status = 'accepted' AND enabled = 1 "
                "ORDER BY position",
                (intent["id"],)
            )

            for query in queries:
                scope.append((dict(member), dict(intent), dict(query)))

    return scope


# --------------------------------------------------
# SEARCH PHASE
# --------------------------------------------------

def run_search(task, settings, refresh, state):
    """
    One (query, source) search, run in a worker thread.
    Returns (task, items, from_cache, error, exhausted); `exhausted` is
    None when there is nothing to cache, else the engine's "no more
    pages" flag for the job thread to store. Workers never write to the
    database, so they cannot lock it for the job thread.
    """

    member, intent, query, source, adapted = task

    category = CATEGORIES.get(intent["category"], {})

    max_age = CURRENT_CACHE_DAYS if category.get("fresh") else settings["cache_days"]

    count = settings["images_per_source"]

    if not refresh and max_age > 0:

        try:
            cached = cache.get_cached(source, adapted, count, max_age)
        except Exception:
            cached = None

        if cached is not None:
            return task, cached, True, None, None

    if state["offline"]:
        return task, [], False, OFFLINE_SKIP, None

    if source.engine in state["blocked"]:
        return task, [], False, f"skipped: {source.engine} is blocking requests ({state['blocked'][source.engine]})", None

    try:
        items, exhausted, error = source.search(adapted, count)
    except SearxngUnavailable as error:
        state["offline"] = str(error)
        return task, [], False, f"failed: {error}", None
    except EngineBlocked as error:
        state["blocked"][source.engine] = str(error)
        return task, [], False, f"blocked: {error}", None
    except Exception as error:
        return task, [], False, f"failed: {error}", None

    return task, items, False, error, exhausted if (items or exhausted) else None


def record_search(job_id, project, settings, task, items, from_cache, error):
    """Query log entry + raw results for one finished search."""

    member, intent, query, source, adapted = task

    run_id = db.insert(
        "search_runs",
        job_id=job_id,
        query_id=query["id"],
        source_id=source.id,
        adapted_query=adapted,
        requested=settings["images_per_source"],
        returned=len(items),
        from_cache=int(from_cache),
        error=error,
        created_at=db.now()
    )

    found_at = db.now()

    db.executemany(
        """
        INSERT INTO results (project_id, cast_member_id, intent_id, query_id, search_run_id,
            job_id, source_id, rank, title, page_url, image_url, thumbnail_url,
            width, height, found_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (project["id"], member["id"], intent["id"], query["id"], run_id, job_id,
             source.id, rank, item["title"], item["page_url"], item["image_url"],
             item["thumbnail_url"], item["width"], item["height"], found_at)
            for rank, item in enumerate(items)
        ]
    )


def search_phase(job_id, project, scope, sources, refresh):

    settings = project["settings"]

    tasks = []

    for member, intent, query in scope:

        exclude = CATEGORIES.get(intent["category"], {}).get("exclude", [])

        for source in sources:

            adapted = source.adapt(query["text"], exclude if settings["use_exclusions"] else ())

            tasks.append((member, intent, query, source, adapted))

    total = len(tasks)

    update_job(job_id, status="running", phase="Searching sources", done=0, total=total)

    state = {"offline": None, "blocked": {}}

    engines = {source.engine for source in sources}

    done = 0

    # Engines run in parallel with each other; requests to one engine
    # are serialised and paced inside the SearXNG client.
    executor = ThreadPoolExecutor(max_workers=max(2, len(engines) + 1))

    try:

        futures = [executor.submit(run_search, task, settings, refresh, state) for task in tasks]

        for future in as_completed(futures):

            task, items, from_cache, error, exhausted = future.result()

            if exhausted is not None:
                cache.store(task[3], task[4], items, exhausted)

            # Once SearXNG is gone the remaining tasks return at once
            # without searching; they are not worth a query-log entry.
            if error == OFFLINE_SKIP:
                continue

            record_search(job_id, project, settings, task, items, from_cache, error)

            done += 1

            if done % 5 == 0 or done == total:
                update_job(job_id, done=done, message=f"{task[3].name}: {task[4]}")

        # SearXNG went away mid-run. Everything that finished is saved
        # and cached, so a retry picks up where this run stopped.
        if state["offline"]:
            raise SearxngUnavailable(
                f"{state['offline']} — it stopped responding after {done} of {total} searches. "
                "Start Docker Desktop / SearXNG, then press Retry: finished searches are "
                "reused from the cache."
            )

    finally:
        executor.shutdown(wait=False, cancel_futures=True)


# --------------------------------------------------
# VERIFICATION PHASE
# --------------------------------------------------

def verify_cast_member(member_id, project, source_rank, job_id):
    """Identity, minimum size and duplicates for every result of one cast member."""

    settings = project["settings"]

    member = db.query_one("SELECT * FROM cast_members WHERE id = ?", (member_id,))

    rows = [
        dict(row) for row in db.query(
            """
            SELECT r.*, i.category, i.params_json
            FROM results r JOIN intents i ON i.id = r.intent_id
            WHERE r.cast_member_id = ?
            """,
            (member_id,)
        )
    ]

    if not rows:
        return

    use_fingerprints = settings["identity"] or settings["dedupe"]

    prints = {}

    if use_fingerprints:

        def progress(done, total):
            update_job(job_id, message=f"{member['actor']}: checked {done} of {total} new images")

        prints = fingerprints.ensure(
            {row["thumbnail_url"] for row in rows},
            progress=progress,
            faces_needed=settings["identity"]
        )

    # ---------- original image sizes the engine did not report ----------
    if settings["min_size"]:

        unknown = [row["image_url"] for row in rows if not row["width"] or not row["height"]]

        if unknown:

            update_job(job_id, message=f"{member['actor']}: reading {len(unknown)} image sizes")

            sizes = fingerprints.ensure_sizes(unknown)

            for row in rows:

                if (not row["width"] or not row["height"]) and sizes.get(row["image_url"]):
                    row["width"], row["height"] = sizes[row["image_url"]]

    # ---------- identity, per image ----------
    candidates = []

    for row in rows:

        params = db.loads(row["params_json"]).get("params", {})

        score, reasons = identity.score_metadata(
            row, member["actor"], params.get("character", ""), params.get("show", "")
        )

        fingerprint = prints.get(row["thumbnail_url"]) or {}

        candidates.append({
            "row": row,
            "category": row["category"],
            "meta_score": score,
            "reasons": reasons,
            "faces": face.from_blob(fingerprint.get("faces")),
            "face_px": db.loads(fingerprint.get("face_px"), []),
            "dhash": fingerprint.get("dhash")
        })

    references = (
        identity.build_references(candidates)
        if settings["identity"] and face.available() else {}
    )

    for candidate in candidates:

        if settings["identity"]:
            status, similarity, note = identity.decide(candidate, references)
        else:
            status, similarity, note = "unverified", None, "identity check off"

        # A manual search with no recognisable person ("Madonna 2026"
        # stored as the whole query) is not checked against a face.
        if candidate["category"] == "manual" and status == "rejected":

            params = db.loads(candidate["row"]["params_json"]).get("params", {})

            if params.get("actor", "") == params.get("query", ""):
                status, note = "uncertain", "no single person identified in this search"

        candidate.update(status=status, similarity=similarity, note=note)

    # ---------- duplicates, per research intent ----------
    #
    # Copies of one photograph share the best identity evidence: a big
    # Bing copy that matches the face confirms a tiny Google thumbnail
    # of the same picture.
    by_intent = {}

    for candidate in candidates:
        by_intent.setdefault(candidate["row"]["intent_id"], []).append(candidate)

    updates = []

    for items in by_intent.values():

        if settings["dedupe"]:
            groups = group_duplicates([
                {"id": c["row"]["id"], "image_url": c["row"]["image_url"], "dhash": c["dhash"]}
                for c in items
            ])
        else:
            groups = {c["row"]["id"]: str(c["row"]["id"]) for c in items}

        members = {}

        for candidate in items:
            members.setdefault(groups[candidate["row"]["id"]], []).append(candidate)

        for group in members.values():

            best = min(group, key=lambda c: identity.STATUS_RANK.get(c["status"], 9))

            for candidate in group:

                row = candidate["row"]

                status, similarity, note = candidate["status"], candidate["similarity"], candidate["note"]

                if identity.STATUS_RANK.get(best["status"], 9) < identity.STATUS_RANK.get(status, 9):
                    status, similarity = best["status"], best["similarity"]
                    note = f"{best['note']} (on another copy of this photo)"

                hidden = None

                if status == "rejected":
                    hidden = "wrong_person"

                elif (
                    settings["min_size"] and row["width"] and row["height"]
                    and (row["width"] < settings["min_width"] or row["height"] < settings["min_height"])
                ):
                    hidden = "too_small"

                candidate.update(status=status, similarity=similarity, note=note, hidden=hidden)

            # One card per photograph: the copy from the highest-priority
            # source, largest first. Hidden copies only lead when every
            # copy is hidden (they then show under "Show removed").
            group.sort(key=lambda c: (
                bool(c["hidden"]),
                source_rank.get(c["row"]["source_id"], 99),
                -((c["row"]["width"] or 0) * (c["row"]["height"] or 0)),
                c["row"]["rank"] or 0
            ))

            key = normalize_url(group[0]["row"]["image_url"]) or str(group[0]["row"]["id"])

            for index, candidate in enumerate(group):

                row = candidate["row"]

                updates.append((
                    candidate["status"], candidate["meta_score"], candidate["similarity"],
                    "; ".join([candidate["note"]] + candidate["reasons"]), candidate["hidden"],
                    row["width"], row["height"], key, int(index == 0), row["id"]
                ))

    db.executemany(
        """
        UPDATE results SET identity_status = ?, identity_score = ?, face_similarity = ?,
            identity_notes = ?, hidden_reason = ?, width = ?, height = ?,
            group_key = ?, is_primary = ?
        WHERE id = ?
        """,
        updates
    )


# --------------------------------------------------
# JOB RUNNER
# --------------------------------------------------

def run_job(job_id, cast_member_ids=None, intent_ids=None):

    try:

        job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

        project = get_project(job["project_id"])

        sources = enabled_sources(project["settings"]["sources"])

        if not sources:
            raise RuntimeError("No sources selected")

        scope = load_scope(project["id"], cast_member_ids, intent_ids)

        if not scope:
            raise RuntimeError("Nothing to search: no enabled queries")

        if instance_engines(max_age=0) is None:
            raise SearxngUnavailable(
                "SearXNG is not reachable. Start Docker Desktop (and the SearXNG "
                "container), then press Retry."
            )

        # A new run replaces the previous results of the same intents.
        intent_scope = sorted({intent["id"] for _, intent, _ in scope})

        for start in range(0, len(intent_scope), 500):
            chunk = intent_scope[start:start + 500]
            db.execute(
                f"DELETE FROM results WHERE intent_id IN ({','.join('?' for _ in chunk)})",
                chunk
            )

        search_phase(job_id, project, scope, sources, bool(job["refresh"]))

        source_rank = {source.id: index for index, source in enumerate(sources)}

        members = sorted({member["id"] for member, _, _ in scope})

        update_job(job_id, phase="Verifying identity and removing duplicates", done=0, total=len(members))

        for index, member_id in enumerate(members):

            verify_cast_member(member_id, project, source_rank, job_id)

            update_job(job_id, done=index + 1)

        db.execute("UPDATE projects SET status = 'ready' WHERE id = ?", (project["id"],))

        update_job(job_id, status="done", phase="Done", message="", finished_at=db.now())

    except BaseException as error:

        traceback.print_exc()

        mark_failed(job_id, str(error) or error.__class__.__name__)

    finally:

        with _running_lock:
            _running.pop(job_id, None)


def mark_failed(job_id, message):
    """Record a failure; retried because the database may be briefly busy."""

    for attempt in range(5):

        try:
            update_job(job_id, status="failed", phase="Failed", message=message[:500], finished_at=db.now())
            return
        except Exception:
            traceback.print_exc()
            time.sleep(1 + attempt)


def check_job(job):
    """
    Watchdog for the job page: a job the database calls "running" but
    whose thread is gone can never finish, so report it as failed.
    """

    if job["status"] not in ("queued", "running"):
        return job

    with _running_lock:
        thread = _running.get(job["id"])

    if thread is not None and thread.is_alive():
        return job

    mark_failed(job["id"], "Research stopped unexpectedly (see the server console). Press Retry: "
                           "finished searches are reused from the cache.")

    return db.query_one("SELECT * FROM jobs WHERE id = ?", (job["id"],))


# --------------------------------------------------
# RESULTS FOR DISPLAY
# --------------------------------------------------

def load_results(project_id, cast_member_id):
    """
    Intents of one cast member with their displayable results:
    one card per photograph, listing every source that found it.
    """

    project = get_project(project_id)

    source_order = [entry["id"] for entry in project["settings"]["sources"]]

    rows = [
        dict(row) for row in db.query(
            """
            SELECT r.*, q.text AS query_text, q.template_id
            FROM results r LEFT JOIN queries q ON q.id = r.query_id
            WHERE r.cast_member_id = ?
            ORDER BY r.id
            """,
            (cast_member_id,)
        )
    ]

    feedback = {}

    for row in db.query(
        "SELECT image_key, intent_id, verdict FROM feedback WHERE project_id = ?", (project_id,)
    ):
        feedback.setdefault((row["image_key"], row["intent_id"]), set()).add(row["verdict"])

    groups = {}

    for row in rows:
        groups.setdefault((row["intent_id"], row["group_key"] or str(row["id"])), []).append(row)

    cards_by_intent = {}

    for (intent_id, group_key), members in groups.items():

        primary = next((m for m in members if m["is_primary"]), members[0])

        sources = []
        seen = set()

        for member in sorted(members, key=lambda m: source_order.index(m["source_id"])
                             if m["source_id"] in source_order else 99):

            key = (member["source_id"], member["page_url"])

            if key in seen:
                continue

            seen.add(key)

            sources.append({
                "source_id": member["source_id"],
                "site": get_source_site(member["page_url"]),
                "page_url": member["page_url"],
                "image_url": member["image_url"],
                "query": member["query_text"]
            })

        image_key = normalize_url(primary["image_url"])

        cards_by_intent.setdefault(intent_id, []).append({
            "id": primary["id"],
            "primary": primary,
            "sources": sources,
            "source_ids": list(dict.fromkeys(s["source_id"] for s in sources)),
            "queries": list(dict.fromkeys(m["query_text"] for m in members if m["query_text"])),
            "hidden": primary["hidden_reason"],
            "feedback": sorted(feedback.get((image_key, intent_id), set()))
        })

    for cards in cards_by_intent.values():
        cards.sort(key=lambda c: (
            source_order.index(c["primary"]["source_id"]) if c["primary"]["source_id"] in source_order else 99,
            c["primary"]["rank"] or 0
        ))

    return cards_by_intent


def intent_counts(cast_member_id):
    """Raw / after identity / after duplicates, per intent."""

    counts = {}

    for row in db.query(
        """
        SELECT intent_id,
            COUNT(*) AS raw,
            SUM(CASE WHEN hidden_reason IS NULL OR hidden_reason = 'too_small' THEN 1 ELSE 0 END) AS identity_ok,
            SUM(CASE WHEN hidden_reason IS NULL THEN 1 ELSE 0 END) AS sized_ok,
            SUM(CASE WHEN hidden_reason IS NULL AND is_primary = 1 THEN 1 ELSE 0 END) AS unique_count,
            SUM(CASE WHEN hidden_reason = 'wrong_person' THEN 1 ELSE 0 END) AS wrong_person,
            SUM(CASE WHEN hidden_reason = 'too_small' THEN 1 ELSE 0 END) AS too_small
        FROM results WHERE cast_member_id = ?
        GROUP BY intent_id
        """,
        (cast_member_id,)
    ):
        counts[row["intent_id"]] = dict(row)

    return counts
