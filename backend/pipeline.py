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
from config import CURRENT_CACHE_DAYS, MAX_ACTIVE_JOBS
from projects import get_project
from research.query_templates import CATEGORIES, PARTNER_TEMPLATE, category_label
from search import cache
from search.searxng_client import EngineBlocked, SearxngUnavailable, instance_engines, unreachable_reason
from search.sources import enabled_sources, get_source_site
from verification import face, fingerprints, identity
from verification.duplicate_detection import group_duplicates, normalize_url


OFFLINE_SKIP = "skipped: SearXNG is offline"

_running = {}
_running_lock = threading.Lock()

# Jobs asked to stop while running; checked often by the job thread.
_cancelled = set()


class JobCancelled(Exception):
    """An editor stopped the job."""


# --------------------------------------------------
# SEARCH QUEUE
# --------------------------------------------------
#
# Every research job of every editor and both research modes joins one
# queue. At most MAX_ACTIVE_JOBS run at a time (one by default); the rest
# wait as "queued", oldest first, and start by themselves when a running
# job finishes, fails or is cancelled. The queue lives in the database,
# so waiting jobs survive a restart, and _dispatch() is called at every
# point that could free a place, so the queue can't stall.

ACTIVE = ("queued", "running")


def scope_of(job):
    """(cast_member_ids, intent_ids) a job searches; None means all."""

    scope = db.loads(job["scope_json"]) if job["scope_json"] else {}

    cast_ids = set(scope.get("cast_member_ids") or []) or None
    intent_ids = set(scope.get("intent_ids") or []) or None

    return cast_ids, intent_ids


def scope_json(cast_member_ids=None, intent_ids=None):

    if not cast_member_ids and not intent_ids:
        return None

    return db.dumps({
        "cast_member_ids": sorted(cast_member_ids or []),
        "intent_ids": sorted(intent_ids or [])
    })


def start_job(project_id, editor="", refresh=False, cast_member_ids=None, intent_ids=None):
    """
    Queue research of a project (or part of it). The same search asked
    for twice while it is still waiting or running is not queued again.
    """

    scope = scope_json(cast_member_ids, intent_ids)

    with _running_lock:

        for existing in db.query(
            "SELECT * FROM jobs WHERE project_id = ? AND status IN ('queued', 'running') "
            "AND cancel_requested = 0 ORDER BY id",
            (project_id,)
        ):
            if existing["scope_json"] == scope and bool(existing["refresh"]) == bool(refresh):
                return existing["id"]

        job_id = db.insert(
            "jobs",
            project_id=project_id,
            status="queued",
            phase="Waiting in the queue",
            refresh=int(refresh),
            created_by=editor,
            scope_json=scope,
            queued_at=db.now()
        )

    dispatch()

    return job_id


def dispatch():
    """Start waiting jobs, oldest first, while there is room."""

    with _running_lock:

        for job_id in [j for j, thread in _running.items() if not thread.is_alive()]:
            _running.pop(job_id, None)

        while len(_running) < MAX_ACTIVE_JOBS:

            job = db.query_one(
                "SELECT * FROM jobs WHERE status = 'queued' ORDER BY id LIMIT 1"
            )

            if job is None:
                return

            update_job(job["id"], status="running", phase="Starting", started_at=db.now(), message="")

            cast_ids, intent_ids = scope_of(job)

            thread = threading.Thread(
                target=run_job,
                args=(job["id"], cast_ids, intent_ids),
                name=f"research-job-{job['id']}",
                daemon=True
            )

            _running[job["id"]] = thread

            # Started inside the lock so the watchdog never sees it unstarted.
            thread.start()


def queue_position(job):
    """1 for the next job to start, 2 after it...; None when not waiting."""

    if job["status"] != "queued":
        return None

    return db.query_one(
        "SELECT COUNT(*) AS n FROM jobs WHERE status = 'queued' AND id <= ?", (job["id"],)
    )["n"]


def queue_overview():
    """Every running and waiting job, in queue order."""

    return db.query(
        """
        SELECT j.*, p.name AS project_name, p.research_mode
        FROM jobs j JOIN projects p ON p.id = j.project_id
        WHERE j.status IN ('queued', 'running')
        ORDER BY CASE j.status WHEN 'running' THEN 0 ELSE 1 END, j.id
        """
    )


def cancel_job(job_id, editor=""):
    """
    Stop a job. A waiting one leaves the queue at once; a running one
    stops at its next check (within a few seconds) and keeps what it
    already found. Returns False when the job had already ended.
    """

    with _running_lock:

        job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

        if not job or job["status"] not in ACTIVE:
            return False

        if job["status"] == "queued":
            update_job(
                job_id, status="cancelled", phase="Cancelled", cancel_requested=1, cancelled_by=editor,
                message=f"Removed from the queue by {editor or 'an editor'} before it started.",
                finished_at=db.now()
            )
        else:
            update_job(job_id, cancel_requested=1, cancelled_by=editor, message="Stopping…")
            _cancelled.add(job_id)

    dispatch()

    return True


def active_job(project_id):
    """The project's newest waiting or running job, or None."""

    job = db.query_one(
        "SELECT * FROM jobs WHERE project_id = ? AND status IN ('queued', 'running') ORDER BY id DESC",
        (project_id,)
    )

    if job is None:
        return None

    job = check_job(job)

    if job["status"] not in ACTIVE:
        return None

    return {**dict(job), "queue_position": queue_position(job)}


def stop_requested(job_id):
    return job_id in _cancelled


def check_cancelled(job_id):
    if job_id in _cancelled:
        raise JobCancelled()


def update_job(job_id, **values):

    columns = ", ".join(f"{key} = ?" for key in values)

    db.execute(f"UPDATE jobs SET {columns} WHERE id = ?", (*values.values(), job_id))


def recover_interrupted_jobs():
    """
    At start-up: a job that was running when the server stopped can never
    finish, so it is failed (with Retry). Waiting jobs keep their place.
    """

    db.execute(
        "UPDATE jobs SET status = 'failed', phase = 'Failed', "
        "message = 'Interrupted: the server restarted. Press Retry; finished searches are reused.', "
        "finished_at = ? WHERE status = 'running'",
        (db.now(),)
    )

    # A job cancelled while waiting can't be half-way through anything.
    db.execute(
        "UPDATE jobs SET status = 'cancelled', phase = 'Cancelled', finished_at = ? "
        "WHERE status = 'queued' AND cancel_requested = 1",
        (db.now(),)
    )

    dispatch()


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

def run_search(task, settings, refresh, state, namespace=""):
    """
    One (query, source) search, run in a worker thread.
    Returns (task, items, from_cache, error, exhausted); `exhausted` is
    None when there is nothing to cache, else the engine's "no more
    pages" flag for the job thread to store. Workers never write to the
    database, so they cannot lock it for the job thread.
    `namespace` selects a research mode's own cache entries.
    """

    member, intent, query, source, adapted = task

    category = CATEGORIES.get(intent["category"], {})

    max_age = CURRENT_CACHE_DAYS if category.get("fresh") else settings["cache_days"]

    count = settings["images_per_source"]

    if not refresh and max_age > 0:

        try:
            cached = cache.get_cached(source, adapted, count, max_age, namespace)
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


def record_search(job_id, project, settings, task, items, from_cache, error, requested=None):
    """Query log entry + raw results for one finished search."""

    member, intent, query, source, adapted = task

    run_id = db.insert(
        "search_runs",
        job_id=job_id,
        query_id=query["id"],
        source_id=source.id,
        adapted_query=adapted,
        requested=settings["images_per_source"] if requested is None else requested,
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

            # Stopped by an editor: what was found so far is already saved.
            check_cancelled(job_id)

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
                f"SearXNG stopped responding after {done} of {total} searches. "
                f"{unreachable_reason()} Finished searches are reused from the cache on Retry."
            )

    finally:
        executor.shutdown(wait=False, cancel_futures=True)


# --------------------------------------------------
# SEARCH PHASE: THEN & NOW RESEARCH MODE
# --------------------------------------------------
#
# "Images per source" means: per source, per category (Then / Now), per
# cast member. The query variations of a category are sent to a source
# one after another and stop as soon as that source has given that many
# new photographs, so later variations are only searched when earlier
# ones fall short. The target is not a guarantee: nothing is invented
# when a source runs dry, and identity / duplicate checks come after.
#
# Queries the editor added are always searched, each for up to the same
# number of new photographs, on top of the target.

THEN_NOW_CACHE = "then_now"

# The optional "actor + partner" query may fill at most this share of a
# source's Now photographs, so relationship photos never dominate.
PARTNER_SHARE = 0.2

# A source that is blocked or offline answers every further query the
# same way; one query-log line for it is enough.
STOP_PREFIXES = ("skipped:", "blocked:")


def then_now_search(task, settings, refresh, state):
    """
    All queries of one (cast member, category) for one source, run in a
    worker thread. Returns (task, outcomes); each outcome is
    (query, adapted, kept, raw_items, from_cache, error, exhausted, requested).
    """

    member, intent, source, queries = task

    target = settings["images_per_source"]

    exclude = CATEGORIES.get(intent["category"], {}).get("exclude", []) if settings["use_exclusions"] else ()

    standard = [q for q in queries if q["template_id"] not in (PARTNER_TEMPLATE, "editor.custom")]
    partner = [q for q in queries if q["template_id"] == PARTNER_TEMPLATE]
    extra = [q for q in queries if q["template_id"] == "editor.custom"]

    reserve = max(1, round(target * PARTNER_SHARE)) if partner and target > 1 else 0

    collected = set()
    searched = set()
    outcomes = []
    stopped = False

    def search(query, need):

        nonlocal stopped

        if stopped or need <= 0 or query["id"] in searched:
            return

        searched.add(query["id"])

        adapted = source.adapt(query["text"], exclude)

        _, items, from_cache, error, exhausted = run_search(
            (member, intent, query, source, adapted), settings, refresh, state, THEN_NOW_CACHE
        )

        kept = []

        for item in items:

            key = normalize_url(item["image_url"]) or item["image_url"]

            if key in collected:
                continue

            collected.add(key)
            kept.append(item)

            if len(kept) >= need:
                break

        outcomes.append((query, adapted, kept, items, from_cache, error, exhausted, need))

        if error == OFFLINE_SKIP or (error or "").startswith(STOP_PREFIXES):
            stopped = True

    def fill(group, limit):
        for query in group:
            search(query, limit - len(collected))

    fill(standard, target - reserve)
    fill(partner, target)
    fill(standard, target)

    for query in extra:
        search(query, target)

    return task, outcomes


def then_now_search_phase(job_id, project, scope, sources, refresh):
    """
    Search every (cast member, category) on every source. Returns
    {(intent_id, source_id): (succeeded, new_count)} for replace_previous.
    """

    settings = project["settings"]

    grouped = {}

    for member, intent, query in scope:
        grouped.setdefault(intent["id"], (member, intent, []))[2].append(query)

    tasks = [
        (member, intent, source, queries)
        for member, intent, queries in grouped.values()
        for source in sources
    ]

    total = len(tasks)

    update_job(job_id, status="running", phase="Searching sources", done=0, total=total)

    state = {"offline": None, "blocked": {}}

    engines = {source.engine for source in sources}

    outcome_by_pair = {}

    done = 0

    executor = ThreadPoolExecutor(max_workers=max(2, len(engines) + 1))

    try:

        futures = [executor.submit(then_now_search, task, settings, refresh, state) for task in tasks]

        for future in as_completed(futures):

            check_cancelled(job_id)

            task, outcomes = future.result()

            member, intent, source, _ = task

            succeeded = bool(outcomes)
            new_count = 0

            for query, adapted, kept, items, from_cache, error, exhausted, requested in outcomes:

                if exhausted is not None:
                    cache.store(source, adapted, items, exhausted, THEN_NOW_CACHE)

                if error:
                    succeeded = False

                if error == OFFLINE_SKIP:
                    continue

                record_search(
                    job_id, project, settings, (member, intent, query, source, adapted),
                    kept, from_cache, error, requested=requested
                )

                new_count += len(kept)

            outcome_by_pair[(intent["id"], source.id)] = (succeeded and new_count > 0, new_count)

            done += 1

            if done % 5 == 0 or done == total:
                update_job(job_id, done=done, message=f"{source.name}: {member['actor']} · {category_label(intent['category'])}")

    finally:
        executor.shutdown(wait=False, cancel_futures=True)

        # Also when SearXNG went away: what finished is settled now.
        replace_previous(job_id, settings, outcome_by_pair)

    if state["offline"]:
        raise SearxngUnavailable(
            f"SearXNG stopped responding after {done} of {total} searches. "
            f"{unreachable_reason()} Finished searches are reused from the cache on Retry."
        )


def replace_previous(job_id, settings, outcome_by_pair):
    """
    Then & Now mode: a new search replaces a source's earlier photos for
    one category only when it worked and found at least as many (or the
    full target). Otherwise the earlier photos stay, and only the new
    photos they don't already include are added. Other categories,
    sources and cast members are never touched.
    """

    target = settings["images_per_source"]

    for (intent_id, source_id), (succeeded, new_count) in outcome_by_pair.items():

        old = db.query(
            "SELECT id, image_url FROM results WHERE intent_id = ? AND source_id = ? "
            "AND (job_id IS NULL OR job_id != ?)",
            (intent_id, source_id, job_id)
        )

        if not old:
            continue

        if succeeded and new_count >= min(len(old), target):
            db.executemany("DELETE FROM results WHERE id = ?", [(row["id"],) for row in old])
            continue

        known = {normalize_url(row["image_url"]) or row["image_url"] for row in old}

        repeats = [
            (row["id"],)
            for row in db.query(
                "SELECT id, image_url FROM results WHERE intent_id = ? AND source_id = ? AND job_id = ?",
                (intent_id, source_id, job_id)
            )
            if (normalize_url(row["image_url"]) or row["image_url"]) in known
        ]

        db.executemany("DELETE FROM results WHERE id = ?", repeats)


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
            faces_needed=settings["identity"],
            should_stop=lambda: stop_requested(job_id)
        )

        check_cancelled(job_id)

    # ---------- original image sizes the engine did not report ----------
    if settings["min_size"]:

        unknown = [row["image_url"] for row in rows if not row["width"] or not row["height"]]

        if unknown:

            update_job(job_id, message=f"{member['actor']}: reading {len(unknown)} image sizes")

            sizes = fingerprints.ensure_sizes(unknown, should_stop=lambda: stop_requested(job_id))

            check_cancelled(job_id)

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
    """A job's thread: research, then record how it ended and start the next."""

    try:

        research(job_id, cast_member_ids, intent_ids)

    except JobCancelled:

        mark_cancelled(job_id)

    except BaseException as error:

        traceback.print_exc()

        mark_failed(job_id, str(error) or error.__class__.__name__)

    finally:

        with _running_lock:
            _running.pop(job_id, None)
            _cancelled.discard(job_id)

        # The next waiting job starts, whatever happened to this one.
        try:
            dispatch()
        except Exception:
            traceback.print_exc()


def research(job_id, cast_member_ids=None, intent_ids=None):
    """Search, verify and finish one job. Raises JobCancelled when stopped."""

    check_cancelled(job_id)

    job = db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))

    project = get_project(job["project_id"])

    sources = enabled_sources(project["settings"]["sources"])

    if not sources:
        raise RuntimeError("No sources selected")

    scope = load_scope(project["id"], cast_member_ids, intent_ids)

    if not scope:
        raise RuntimeError("Nothing to search: no enabled queries")

    if instance_engines(max_age=0) is None:
        raise SearxngUnavailable(unreachable_reason())

    if project["research_mode"] == "then_now":

        # Earlier results are replaced per category and source only
        # once the new search has worked (see replace_previous).
        then_now_search_phase(job_id, project, scope, sources, bool(job["refresh"]))

    else:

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

        check_cancelled(job_id)

        verify_cast_member(member_id, project, source_rank, job_id)

        update_job(job_id, done=index + 1)

    db.execute("UPDATE projects SET status = 'ready' WHERE id = ?", (project["id"],))

    update_job(job_id, status="done", phase="Done", message="", finished_at=db.now())


def mark_cancelled(job_id):

    job = db.query_one("SELECT cancelled_by FROM jobs WHERE id = ?", (job_id,))

    by = (job["cancelled_by"] if job else "") or "an editor"

    for attempt in range(5):

        try:
            update_job(
                job_id, status="cancelled", phase="Cancelled", finished_at=db.now(),
                message=f"Stopped by {by}. Photos found before that are kept but may not be checked yet; "
                        "Retry searches again (finished searches come from the cache)."
            )
            return
        except Exception:
            traceback.print_exc()
            time.sleep(1 + attempt)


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
    Watchdog for the job and results pages. A waiting job nudges the
    queue (in case a place is free); a job the database calls "running"
    but whose thread is gone can never finish, so it is reported as
    failed (or cancelled, if that was asked for) and the queue moves on.
    """

    if job["status"] not in ACTIVE:
        return job

    with _running_lock:
        thread = _running.get(job["id"])

    if job["status"] == "queued" or (thread is not None and thread.is_alive()):
        dispatch()
        return db.query_one("SELECT * FROM jobs WHERE id = ?", (job["id"],))

    if job["cancel_requested"]:
        mark_cancelled(job["id"])
    else:
        mark_failed(job["id"], "Research stopped unexpectedly (see the server console). Press Retry: "
                               "finished searches are reused from the cache.")

    dispatch()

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
