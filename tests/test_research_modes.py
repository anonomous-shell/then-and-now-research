"""
The two research modes: project creation, the Then & Now workflow,
research-access permissions and backward compatibility.

Searching is faked, so these tests never contact a search engine.

    venv\\Scripts\\python -m unittest discover -s tests
"""

import os
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

import auth  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402
import pipeline  # noqa: E402
import projects  # noqa: E402
from research.query_templates import CATEGORIES, PARTNER_TEMPLATE  # noqa: E402
from research.then_now import build_then_now_tasks  # noqa: E402
from search import cache  # noqa: E402
from search.sources import SOURCES_BY_ID, SearxngSource  # noqa: E402
from verification import identity  # noqa: E402


SCRIPT = """DOC MARTIN (2004)

CAROLINE CATZ as LOUISA GLASSON
She was 34 when Louisa Glasson arrived in Portwenn. She lives in Cornwall with her husband, the actor Michael Higgs.
In 2019 she was caught up in a scandal over a parking ticket, and she later launched a career in directing.

MARTIN CLUNES as DR MARTIN ELLINGHAM
He was already famous from Men Behaving Badly when the show began.
"""

COLLAGE = re.compile(r"then\s*(and|&|vs\.?)\s*now|before\s*(and\s*)?after", re.IGNORECASE)


def queries_of(intent):
    return [q["text"] for q in intent["queries"]]


# --------------------------------------------------
# A FAKE SEARCH ENGINE
# --------------------------------------------------

class FakeSearch:
    """Stands in for SearxngSource.search; records every request."""

    def __init__(self):
        self.calls = []
        self.limits = {}      # query substring -> at most this many results
        self.failing = set()  # source ids that raise

    def __call__(self, source, adapted, count):

        self.calls.append((source.id, adapted))

        if source.id in self.failing:
            raise RuntimeError("engine error")

        n = count

        for part, limit in self.limits.items():
            if part in adapted:
                n = min(n, limit)

        slug = re.sub(r"\W+", "-", adapted.lower()).strip("-")

        return [
            {
                "title": f"{adapted} photo {i}",
                "page_url": f"https://page.test/{source.id}/{slug}/{i}",
                "image_url": f"https://img.test/{source.id}/{slug}/{i}.jpg",
                "thumbnail_url": f"https://img.test/{source.id}/{slug}/{i}.jpg",
                "width": 800,
                "height": 600
            }
            for i in range(n)
        ], False, None


def then_now_settings(**overrides):

    settings = projects.default_settings()

    settings.update({
        "images_per_source": 5,
        "queries_per_intent": 3,
        "cache_days": 0,
        "reference_year": 2026,
        "analyzer": "rules",
        "sources": [{"id": s, "enabled": True} for s in ("google", "bing", "pinterest")]
    })
    settings.update(overrides)
    settings["sources"] = projects.normalise_source_settings(settings["sources"])

    return settings


def run_job_now(project_id, **kwargs):
    """Run a research job in this thread, with searching faked."""

    job_id = db.insert(
        "jobs", project_id=project_id, status="running", phase="Starting",
        refresh=int(kwargs.pop("refresh", False)), created_by="test", started_at=db.now()
    )

    pipeline.run_job(job_id, **kwargs)

    return db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))


class FakeSearching(unittest.TestCase):

    def setUp(self):

        db.init_db()

        # Each test starts with an empty search cache (Now results are
        # cached for days even with cache_days 0).
        db.execute("DELETE FROM search_cache")

        self.search = FakeSearch()

        patches = [
            mock.patch.object(SearxngSource, "search", new=lambda s, q, c: self.search(s, q, c)),
            mock.patch.object(pipeline, "instance_engines", return_value={}),
            mock.patch.object(pipeline.fingerprints, "ensure", return_value={}),
            mock.patch.object(pipeline.fingerprints, "ensure_sizes", return_value={})
        ]

        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def new_project(self, **settings):

        project_id = projects.create_project(
            "Doc Martin", "script", then_now_settings(**settings), "test", research_mode="then_now"
        )
        projects.analyze_script(project_id, SCRIPT)

        return project_id

    def intent(self, project_id, actor, category):
        return db.query_one(
            "SELECT i.* FROM intents i JOIN cast_members c ON c.id = i.cast_member_id "
            "WHERE c.project_id = ? AND c.actor = ? AND i.category = ?",
            (project_id, actor, category)
        )

    def results(self, intent_id, source_id=None):
        sql = "SELECT * FROM results WHERE intent_id = ?"
        params = [intent_id]
        if source_id:
            sql += " AND source_id = ?"
            params.append(source_id)
        return db.query(sql, params)


# --------------------------------------------------
# 25.2 THEN & NOW RESEARCH PLAN
# --------------------------------------------------

class ThenNowPlan(unittest.TestCase):

    def plan(self, section=SCRIPT.split("LOUISA GLASSON")[1], **kwargs):
        return build_then_now_tasks(
            "Caroline Catz", "Louisa Glasson", section, show="Doc Martin",
            show_years=[2004], reference_year=2026, **kwargs
        )

    def test_exactly_then_and_now(self):
        self.assertEqual([i["category"] for i in self.plan()["intents"]], ["tn_then", "tn_now"])

    def test_then_uses_actor_character_and_show(self):

        then = queries_of(self.plan()["intents"][0])

        self.assertEqual(then[0], "Caroline Catz Louisa Glasson")
        self.assertIn("Caroline Catz Doc Martin Louisa Glasson", then)
        self.assertIn("Caroline Catz as Louisa Glasson", then)

        for query in then:
            self.assertNotRegex(query, r"20(2[4-6])", "no 'now' years in Then")

    def test_now_uses_the_real_name_and_the_current_year(self):

        now = queries_of(self.plan()["intents"][1])

        self.assertEqual(now[0], "Caroline Catz 2026")
        self.assertIn("Caroline Catz 2025", now)

        for query in now:
            self.assertTrue(query.startswith("Caroline Catz"))
            self.assertNotIn("Louisa", query, "the character is not the actor's real-life identity")
            self.assertNotIn("Doc Martin", query)

    def test_year_setting_is_respected(self):
        plan =build_then_now_tasks("Caroline Catz", "Louisa Glasson", "", show="Doc Martin", reference_year=2030)
        self.assertEqual(queries_of(plan["intents"][1])[:2], ["Caroline Catz 2030", "Caroline Catz 2029"])

    def test_partner_is_one_optional_query_inside_now(self):

        then, now = self.plan()["intents"]

        partner = [q for q in now["queries"] if q["template_id"] == PARTNER_TEMPLATE]

        self.assertEqual([q["text"] for q in partner], ["Caroline Catz Michael Higgs"])
        self.assertNotIn("Michael Higgs", " ".join(queries_of(then)))

        # Without a named partner there is no relationship query at all.
        plain = build_then_now_tasks("Caroline Catz", "Louisa Glasson", "She lives in Cornwall.", show="Doc Martin")
        self.assertFalse([q for q in plain["intents"][1]["queries"] if q["template_id"] == PARTNER_TEMPLATE])

    def test_script_topics_are_not_researched(self):

        plan = self.plan()
        everything = " ".join(q for i in plan["intents"] for q in queries_of(i)).lower()

        for topic in ("scandal", "parking", "directing", "cornwall", "career"):
            self.assertNotIn(topic, everything)

    def test_never_asks_for_a_collage(self):

        for intent in self.plan()["intents"]:
            for query in queries_of(intent):
                self.assertNotRegex(query, COLLAGE)

        self.assertIn("then and now", CATEGORIES["tn_then"]["exclude"])
        self.assertIn("before and after", CATEGORIES["tn_now"]["exclude"])
        # Only query exclusions: "fan art" never filters Now, and nothing removes results by caption.
        self.assertNotIn("fan art", CATEGORIES["tn_now"]["exclude"])

    def test_actor_playing_themselves_gets_show_queries(self):

        plan = build_then_now_tasks("Dick Martin", "Self, Host", "", show="Happy Days", reference_year=2026)
        then = queries_of(plan["intents"][0])

        self.assertTrue(then)
        self.assertTrue(all("Happy Days" in q for q in then), then)
        self.assertEqual(plan["intents"][0]["label"], "Dick Martin in Happy Days")

    def test_late_actor_gets_later_life_photos_in_now(self):

        plan = build_then_now_tasks(
            "Bill Smith", "Sam Jones", "He died in 2016, aged 80, at home.", show="Old Show", reference_year=2026
        )

        now = plan["intents"][1]

        self.assertEqual(now["category"], "tn_now")
        self.assertIn("Bill Smith 2015", queries_of(now))
        self.assertNotIn("Bill Smith 2026", queries_of(now))

    def test_then_and_now_use_the_right_reference_faces(self):
        self.assertIn("tn_then", identity.THEN_CATEGORIES)
        self.assertIn("tn_now", identity.NOW_CATEGORIES)


# --------------------------------------------------
# 25.2 THEN & NOW SEARCHING
# --------------------------------------------------

class ThenNowSearch(FakeSearching):

    def test_project_has_two_categories_per_cast_member(self):

        project_id = self.new_project()

        for member in projects.load_plan(project_id):
            self.assertEqual([i["category"] for i in member["intents"]], ["tn_then", "tn_now"])

    def test_count_is_per_source_per_category_per_cast_member(self):

        project_id = self.new_project()

        job = run_job_now(project_id)

        self.assertEqual(job["status"], "done", job["message"])

        for actor in ("Caroline Catz", "Martin Clunes"):
            for category in ("tn_then", "tn_now"):
                intent = self.intent(project_id, actor, category)
                for source in ("google", "bing", "pinterest"):
                    self.assertEqual(len(self.results(intent["id"], source)), 5, (actor, category, source))

    def test_later_variations_only_run_when_needed(self):

        project_id = self.new_project()
        run_job_now(project_id)

        then_calls = [q for s, q in self.search.calls if s == "google" and "Clunes" in q and "2026" not in q
                      and "2025" not in q and "recent" not in q]

        # The first Then query filled Google's 5 on its own.
        self.assertEqual(len(then_calls), 1, then_calls)

    def test_a_short_query_is_topped_up_by_the_next_variation(self):

        self.search.limits = {"Caroline Catz Louisa Glasson": 2}

        project_id = self.new_project()
        run_job_now(project_id)

        intent = self.intent(project_id, "Caroline Catz", "tn_then")

        self.assertEqual(len(self.results(intent["id"], "bing")), 5)

        asked = [
            row["requested"] for row in db.query(
                "SELECT s.requested FROM search_runs s JOIN queries q ON q.id = s.query_id "
                "WHERE q.intent_id = ? AND s.source_id = 'bing' ORDER BY s.id", (intent["id"],)
            )
        ]
        self.assertEqual(asked, [5, 3])

    def test_partner_photos_never_dominate_now(self):

        project_id = self.new_project()
        run_job_now(project_id)

        intent = self.intent(project_id, "Caroline Catz", "tn_now")

        for source in ("google", "bing", "pinterest"):
            rows = db.query(
                "SELECT q.template_id FROM results r JOIN queries q ON q.id = r.query_id "
                "WHERE r.intent_id = ? AND r.source_id = ?", (intent["id"], source)
            )
            partner = [r for r in rows if r["template_id"] == PARTNER_TEMPLATE]
            self.assertEqual(len(rows), 5)
            self.assertEqual(len(partner), 1)

    def test_source_priority_orders_the_results(self):

        project_id = self.new_project(sources=[
            {"id": "pinterest", "enabled": True}, {"id": "google", "enabled": True}, {"id": "bing", "enabled": True}
        ])
        run_job_now(project_id)

        member = projects.load_plan(project_id)[0]
        cards = pipeline.load_results(project_id, member["id"])
        then = next(i for i in member["intents"] if i["category"] == "tn_then")

        self.assertEqual(cards[then["id"]][0]["primary"]["source_id"], "pinterest")

    def test_identity_size_and_duplicate_checks_still_run(self):

        project_id = self.new_project(min_width=1000)
        run_job_now(project_id)

        intent = self.intent(project_id, "Caroline Catz", "tn_then")
        rows = self.results(intent["id"])

        self.assertTrue(all(r["identity_status"] for r in rows), "identity checked")
        self.assertTrue(all(r["hidden_reason"] == "too_small" for r in rows), "800px < 1000px minimum")
        self.assertTrue(all(r["group_key"] for r in rows), "duplicate groups assigned")

    def test_refreshing_then_does_not_touch_now(self):

        project_id = self.new_project()
        run_job_now(project_id)

        then = self.intent(project_id, "Caroline Catz", "tn_then")
        now = self.intent(project_id, "Caroline Catz", "tn_now")
        other = self.intent(project_id, "Martin Clunes", "tn_then")

        now_before = {r["id"] for r in self.results(now["id"])}
        other_before = {r["id"] for r in self.results(other["id"])}

        run_job_now(project_id, refresh=True, intent_ids={then["id"]})

        self.assertEqual({r["id"] for r in self.results(now["id"])}, now_before)
        self.assertEqual({r["id"] for r in self.results(other["id"])}, other_before)
        self.assertEqual(len(self.results(then["id"], "google")), 5)

    def test_refreshing_now_does_not_touch_then(self):

        project_id = self.new_project()
        run_job_now(project_id)

        then = self.intent(project_id, "Caroline Catz", "tn_then")
        now = self.intent(project_id, "Caroline Catz", "tn_now")

        then_before = {r["id"] for r in self.results(then["id"])}

        run_job_now(project_id, refresh=True, intent_ids={now["id"]})

        self.assertEqual({r["id"] for r in self.results(then["id"])}, then_before)

    def test_a_failed_refresh_keeps_the_earlier_photos(self):

        project_id = self.new_project()
        run_job_now(project_id)

        then = self.intent(project_id, "Caroline Catz", "tn_then")
        before = {r["image_url"] for r in self.results(then["id"], "google")}

        self.search.failing = {"google"}

        run_job_now(project_id, refresh=True, intent_ids={then["id"]})

        self.assertEqual({r["image_url"] for r in self.results(then["id"], "google")}, before)

        errors = db.query(
            "SELECT s.error FROM search_runs s JOIN queries q ON q.id = s.query_id "
            "WHERE q.intent_id = ? AND s.source_id = 'google' AND s.error IS NOT NULL", (then["id"],)
        )
        self.assertTrue(errors, "the failure is in the query log, not hidden")

    def test_a_shorter_refresh_does_not_delete_earlier_photos(self):

        project_id = self.new_project()
        run_job_now(project_id)

        then = self.intent(project_id, "Caroline Catz", "tn_then")
        before = {r["image_url"] for r in self.results(then["id"], "bing")}

        # Every query now finds a single photo.
        self.search.limits = {"Caroline": 1}

        run_job_now(project_id, refresh=True, intent_ids={then["id"]})

        self.assertTrue(before <= {r["image_url"] for r in self.results(then["id"], "bing")})

    def test_nothing_is_invented_when_a_source_runs_dry(self):

        self.search.limits = {"Clunes": 0}

        project_id = self.new_project()
        job = run_job_now(project_id)

        self.assertEqual(job["status"], "done")
        intent = self.intent(project_id, "Martin Clunes", "tn_now")
        self.assertEqual(self.results(intent["id"]), [])

    def test_extra_search_joins_the_chosen_category(self):

        project_id = self.new_project()
        member = projects.load_plan(project_id)[0]

        intent_id = projects.add_then_now_search(project_id, member["id"], "tn_then", "Portwenn school")

        self.assertEqual(intent_id, self.intent(project_id, "Caroline Catz", "tn_then")["id"])
        self.assertTrue(db.query_one(
            "SELECT 1 FROM queries WHERE intent_id = ? AND text = 'Caroline Catz Portwenn school'", (intent_id,)
        ))
        categories = {i["category"] for i in projects.load_plan(project_id)[0]["intents"]}
        self.assertEqual(categories, {"tn_then", "tn_now"}, "no third category")

    def test_cache_is_kept_apart_from_detailed_research(self):

        google = SOURCES_BY_ID["google"]

        # Detailed Research keys are unchanged from before.
        self.assertEqual(cache.cache_key(google, "Caroline Catz 2026"), "google images||caroline catz 2026")
        self.assertNotEqual(
            cache.cache_key(google, "Caroline Catz 2026", pipeline.THEN_NOW_CACHE),
            cache.cache_key(google, "Caroline Catz 2026")
        )

        cache.store(google, "Shared query", [{"image_url": "x"}], True)
        self.assertIsNone(cache.get_cached(google, "Shared query", 1, 7, pipeline.THEN_NOW_CACHE))


class DetailedResearchUnchanged(FakeSearching):

    def test_detailed_project_still_plans_topics(self):

        project_id = projects.create_project("Doc Martin", "script", then_now_settings(), "test")
        projects.analyze_script(project_id, SCRIPT)

        project = projects.get_project(project_id)
        categories = {i["category"] for i in projects.load_plan(project_id)[0]["intents"]}

        self.assertEqual(project["research_mode"], "detailed")
        self.assertTrue({"then", "character", "current"} <= categories)
        self.assertFalse(categories & {"tn_then", "tn_now"})

    def test_detailed_count_is_still_per_query(self):

        project_id = projects.create_project("Doc Martin", "script", then_now_settings(), "test")
        projects.analyze_script(project_id, SCRIPT)

        job = run_job_now(project_id)
        self.assertEqual(job["status"], "done", job["message"])

        # Every query was searched on every source, 5 results each.
        runs = db.query(
            "SELECT s.requested, s.returned FROM search_runs s WHERE s.job_id = ?", (job["id"],)
        )
        scope = pipeline.load_scope(project_id)

        self.assertEqual(len(runs), len(scope) * 3)
        self.assertTrue(all(r["requested"] == 5 and r["returned"] == 5 for r in runs))


# --------------------------------------------------
# 25.1 + 25.3 PROJECT CREATION AND PERMISSIONS
# --------------------------------------------------

class ModesAndPermissions(unittest.TestCase):

    @classmethod
    def setUpClass(cls):

        db.init_db()

        for name, admin, access in [
            ("Boss", True, "detailed"), ("Dee", False, "detailed"),
            ("Tina", False, "then_now"), ("Bo", False, "both")
        ]:
            auth.save_account(name, "password123", is_admin=admin)
            auth.set_research_access(name, access)

        cls.detailed = projects.create_project("Detailed one", "script", projects.default_settings(), "Dee")
        cls.then_now = projects.create_project(
            "Then now one", "script", projects.default_settings(), "Tina", research_mode="then_now"
        )

        for project_id in (cls.detailed, cls.then_now):

            member = db.insert("cast_members", project_id=project_id, position=0, actor="Caroline Catz",
                               character="Louisa Glasson", section_text="", notes_json="{}", enabled=1)
            intent = db.insert("intents", cast_member_id=member, position=0, category="tn_then",
                               label="x", params_json="{}")
            query = db.insert("queries", intent_id=intent, position=0, text="Caroline Catz Louisa Glasson",
                              template_id="t", status="accepted", enabled=1)
            db.insert("results", project_id=project_id, cast_member_id=member, intent_id=intent,
                      query_id=query, source_id="google", rank=0, title="t",
                      page_url=f"https://p.test/{project_id}", image_url=f"https://i.test/{project_id}.jpg",
                      thumbnail_url=f"https://i.test/{project_id}.jpg", found_at=db.now())
            db.insert("jobs", project_id=project_id, status="done", phase="Done", created_by="x",
                      started_at=db.now())
            db.execute("UPDATE projects SET status = 'ready' WHERE id = ?", (project_id,))

    def setUp(self):
        auth._failures.clear()
        main.app.config["TESTING"] = True

    def client(self, name):
        client = main.app.test_client()
        client.post("/login", data={"name": name, "password": "password123"})
        return client

    def job_of(self, project_id):
        return db.query_one("SELECT id FROM jobs WHERE project_id = ?", (project_id,))["id"]

    def result_of(self, project_id):
        return db.query_one("SELECT id FROM results WHERE project_id = ?", (project_id,))["id"]

    def protected(self, project_id):
        """Every way in to one project's data."""

        job = self.job_of(project_id)

        return [
            ("get", f"/projects/{project_id}", None),
            ("get", f"/projects/{project_id}/plan", None),
            ("get", f"/projects/{project_id}/results", None),
            ("get", f"/projects/{project_id}/log", None),
            ("get", f"/jobs/{job}", None),
            ("get", f"/api/jobs/{job}", None),
            ("post", f"/jobs/{job}/retry", {}),
            ("post", f"/projects/{project_id}/plan", {"action": "save"}),
            ("post", f"/projects/{project_id}/refresh", {}),
            ("post", f"/projects/{project_id}/manual", {"query": "x", "category": "tn_now"}),
            ("post", f"/projects/{project_id}/delete", {})
        ]

    def assert_denied(self, client, project_id):

        for method, path, data in self.protected(project_id):
            response = getattr(client, method)(path, data=data)
            self.assertEqual(response.status_code, 403, f"{method} {path}")
            self.assertNotIn("Caroline", response.get_data(as_text=True))

        response = client.post("/api/feedback", json={"result_id": self.result_of(project_id), "verdict": "useful"})
        self.assertEqual(response.status_code, 403)

        self.assertEqual(client.get(f"/thumb?url=https://i.test/{project_id}.jpg").status_code, 404)

        self.assertTrue(projects.get_project(project_id), "a refused request deletes nothing")

    # ---------- the New Project choice ----------

    def choices(self, name):
        html = self.client(name).get("/projects/new").get_data(as_text=True)
        return ("research=detailed" in html, "research=then_now" in html)

    def test_both_modes_see_both_choices(self):
        self.assertEqual(self.choices("Bo"), (True, True))

    def test_admins_see_both_whatever_their_setting(self):
        self.assertEqual(self.choices("Boss"), (True, True))
        self.assertEqual(self.client("Boss").get("/team").status_code, 200)

    def test_restricted_editors_see_only_their_choice(self):
        self.assertEqual(self.choices("Dee"), (True, False))
        self.assertEqual(self.choices("Tina"), (False, True))

    def test_each_choice_opens_its_own_form(self):

        client = self.client("Bo")

        detailed = client.get("/projects/new?research=detailed").get_data(as_text=True)
        then_now = client.get("/projects/new?research=then_now").get_data(as_text=True)

        self.assertIn('name="research_mode" value="detailed"', detailed)
        self.assertIn('value="manual"', detailed, "Detailed keeps its manual search")
        self.assertIn("per source, for every search query", detailed)

        self.assertIn('name="research_mode" value="then_now"', then_now)
        self.assertNotIn('value="manual"', then_now)
        self.assertIn("per source, for Then and for Now, per cast member", then_now)
        for setting in ("images_per_source", "source_order", "identity", "dedupe", "min_size",
                        "analyzer", "queries_per_intent", "cache_days", "reference_year", "use_exclusions"):
            self.assertIn(f'name="{setting}"', then_now, setting)

    def test_the_mode_is_never_remembered(self):

        client = self.client("Bo")

        response = client.post("/projects", data={
            "research_mode": "then_now", "mode": "script", "name": "Remember me?",
            "script_text": "SHOW (2001)\n\nJANE DOE as MARY\nShe was in it.\n"
        })
        self.assertEqual(response.status_code, 302)

        project = db.query_one("SELECT * FROM projects WHERE name = 'Remember me?'")
        self.assertEqual(project["research_mode"], "then_now")

        # Starting another project asks again; nothing is pre-selected.
        html = client.get("/projects/new").get_data(as_text=True)
        self.assertIn("research=detailed", html)
        self.assertIn("research=then_now", html)
        self.assertNotIn("checked", html)

        # The project keeps its mode when opened again.
        self.assertEqual(projects.get_project(project["id"])["research_mode"], "then_now")
        self.assertIn("Then &amp; Now Research", client.get(f"/projects/{project['id']}/plan").get_data(as_text=True))

    def test_a_request_without_a_mode_is_refused(self):

        response = self.client("Bo").post("/projects", data={"mode": "script", "script_text": "X\n\nA B as C\n"})
        self.assertEqual(response.status_code, 400)

    def test_creating_in_an_unauthorised_mode_is_refused(self):

        script = {"mode": "script", "script_text": "SHOW (2001)\n\nJANE DOE as MARY\n"}

        self.assertEqual(self.client("Dee").post("/projects", data={**script, "research_mode": "then_now"}).status_code, 403)
        self.assertEqual(self.client("Tina").post("/projects", data={**script, "research_mode": "detailed"}).status_code, 403)
        self.assertEqual(self.client("Dee").get("/projects/new?research=then_now").status_code, 403)
        self.assertEqual(self.client("Tina").get("/projects/new?research=detailed&mode=manual").status_code, 403)

    # ---------- opening projects ----------

    def test_detailed_only(self):

        client = self.client("Dee")

        self.assertEqual(client.get(f"/projects/{self.detailed}/results").status_code, 200)
        self.assert_denied(client, self.then_now)

        home = client.get("/").get_data(as_text=True)
        self.assertIn("Detailed one", home)
        self.assertNotIn("Then now one", home)

    def test_then_now_only(self):

        client = self.client("Tina")

        self.assertEqual(client.get(f"/projects/{self.then_now}/results").status_code, 200)
        self.assert_denied(client, self.detailed)

        home = client.get("/").get_data(as_text=True)
        self.assertIn("Then now one", home)
        self.assertNotIn("Detailed one", home)

    def test_both_modes(self):

        client = self.client("Bo")

        for project_id in (self.detailed, self.then_now):
            self.assertEqual(client.get(f"/projects/{project_id}/results").status_code, 200)
            self.assertEqual(client.get(f"/projects/{project_id}/log").status_code, 200)

    def test_failed_searches_say_why(self):

        intent = db.query_one(
            "SELECT i.id, q.id AS query_id FROM intents i JOIN cast_members c ON c.id = i.cast_member_id "
            "JOIN queries q ON q.intent_id = i.id WHERE c.project_id = ?", (self.then_now,)
        )
        job = db.insert("jobs", project_id=self.then_now, status="done", phase="Done", created_by="Tina",
                        started_at=db.now())

        for error in ("blocked: Suspended: access denied", "skipped: google images is blocking requests (x)", None):
            db.insert("search_runs", job_id=job, query_id=intent["query_id"], source_id="google",
                      adapted_query="q", requested=5, returned=0, error=error, created_at=db.now())

        html = self.client("Tina").get(f"/projects/{self.then_now}/results").get_data(as_text=True)

        self.assertIn("2 of 3 searches failed", html)
        self.assertIn("Google Images: blocked by the search engine (2×)", html)

        self.assertEqual(main.describe_search_error("failed: Read timed out. (read timeout=40)"), "timed out")
        self.assertEqual(main.describe_search_error("skipped: SearXNG is offline"), "SearXNG was not reachable")

    def test_insights_only_show_permitted_modes(self):

        db.insert("feedback", project_id=self.then_now, image_key="k", intent_id=None, category="tn_then",
                  found_by=db.dumps([{"template_id": "tn.secret", "source_id": "google"}]),
                  editor="Tina", verdict="useful", created_at=db.now())

        self.assertNotIn("tn.secret", self.client("Dee").get("/insights").get_data(as_text=True))
        self.assertIn("tn.secret", self.client("Tina").get("/insights").get_data(as_text=True))

    # ---------- changing access ----------

    def test_access_changes_apply_to_a_signed_in_editor(self):

        auth.save_account("Flip", "password123")
        client = self.client("Flip")

        self.assertEqual(auth.get_editor("Flip")["research_access"], "detailed", "new editors default to Detailed")
        self.assertEqual(client.get(f"/projects/{self.then_now}/results").status_code, 403)

        admin = self.client("Boss")
        admin.post("/team", data={"action": "set_access", "name": "Flip", "research_access": "both"})

        self.assertEqual(client.get(f"/projects/{self.then_now}/results").status_code, 200)

        admin.post("/team", data={"action": "set_access", "name": "Flip", "research_access": "then_now"})

        self.assertEqual(client.get(f"/projects/{self.detailed}/results").status_code, 403)
        self.assertTrue(auth.authenticate("Flip", "password123"), "same account, same password")
        self.assertTrue(projects.get_project(self.detailed), "losing access deletes nothing")

    def test_team_page_sets_access_when_adding(self):

        admin = self.client("Boss")
        admin.post("/team", data={"action": "add", "name": "Newbie", "password": "password123",
                                  "research_access": "then_now"})

        self.assertEqual(auth.get_editor("Newbie")["research_access"], "then_now")
        self.assertFalse(auth.get_editor("Newbie")["is_admin"])

        html = admin.get("/team").get_data(as_text=True)
        for label in ("Detailed Research Only", "Then &amp; Now Research Only", "Both Research Modes"):
            self.assertIn(label, html)

    def test_editors_cannot_change_access(self):

        response = self.client("Bo").post("/team", data={"action": "set_access", "name": "Bo", "research_access": "both"})
        self.assertEqual(response.status_code, 403)

    def test_admin_keeps_admin_rights_when_access_changes(self):

        auth.save_account("Second", "password123", is_admin=True)
        self.client("Boss").post("/team", data={"action": "set_access", "name": "Second", "research_access": "then_now"})

        second = self.client("Second")

        self.assertTrue(auth.get_editor("Second")["is_admin"])
        self.assertEqual(second.get("/team").status_code, 200)
        self.assertEqual(second.get(f"/projects/{self.detailed}/results").status_code, 200)

    def test_removed_account_is_signed_out(self):

        auth.save_account("Gone", "password123")
        client = self.client("Gone")

        auth.set_flags("Gone", active=False)

        self.assertIn("/login", client.get(f"/projects/{self.detailed}/results").headers["Location"])
        self.assertEqual(client.get(f"/api/jobs/{self.job_of(self.detailed)}").status_code, 401)

    def test_unknown_stored_access_grants_nothing(self):

        auth.save_account("Odd", "password123")
        db.execute("UPDATE editors SET research_access = 'everything' WHERE name = 'Odd'")

        self.assertEqual(auth.allowed_modes(auth.get_editor("Odd")), ())
        self.assertEqual(self.client("Odd").get(f"/projects/{self.detailed}/results").status_code, 403)


# --------------------------------------------------
# 25.4 MIGRATION OF AN EXISTING DATABASE
# --------------------------------------------------

OLD_SCHEMA = """
CREATE TABLE editors (name TEXT PRIMARY KEY, settings_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
    password_hash TEXT, is_admin INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT NOT NULL, mode TEXT NOT NULL, created_by TEXT,
    created_at TEXT NOT NULL, settings_json TEXT NOT NULL, script_text TEXT, production_title TEXT,
    production_years TEXT, analyzer TEXT, status TEXT NOT NULL DEFAULT 'draft');
"""


class Migration(unittest.TestCase):

    def test_existing_database_is_upgraded_without_changing_records(self):

        path = os.path.join(tempfile.mkdtemp(), "old.db")

        old = sqlite3.connect(path)
        old.executescript(OLD_SCHEMA)
        old.execute("INSERT INTO editors VALUES ('Owner', '{}', 'x', 'hash-1', 1, 1)")
        old.execute("INSERT INTO editors VALUES ('Ed', '{\"images_per_source\": 7}', 'x', 'hash-2', 0, 1)")
        old.execute("INSERT INTO editors VALUES ('Off', '{}', 'x', 'hash-3', 0, 0)")
        old.execute("INSERT INTO projects (id, name, mode, created_at, settings_json, status) "
                    "VALUES (1, 'Old script', 'script', 'x', '{}', 'ready'), (2, 'Old manual', 'manual', 'x', '{}', 'ready')")
        old.commit()
        old.close()

        saved_path, saved_connection = db.DATABASE_PATH, getattr(db._local, "connection", None)

        try:
            db.DATABASE_PATH, db._local.connection = path, None

            db.init_db()
            db.init_db()   # safe to run on every start

            editors = {r["name"]: dict(r) for r in db.query("SELECT * FROM editors")}
            project_rows = db.query("SELECT * FROM projects ORDER BY id")

            db.connect().close()
        finally:
            db.DATABASE_PATH, db._local.connection = saved_path, saved_connection

        self.assertEqual({p["research_mode"] for p in project_rows}, {"detailed"})
        self.assertEqual([p["name"] for p in project_rows], ["Old script", "Old manual"])

        self.assertEqual(editors["Ed"]["research_access"], "detailed", "existing editors keep Detailed only")
        self.assertEqual(editors["Ed"]["password_hash"], "hash-2", "passwords untouched")
        self.assertEqual(editors["Ed"]["settings_json"], '{"images_per_source": 7}')
        self.assertEqual(editors["Owner"]["is_admin"], 1, "admins stay admins")
        self.assertEqual(editors["Off"]["active"], 0, "removed access stays removed")


if __name__ == "__main__":
    unittest.main()
