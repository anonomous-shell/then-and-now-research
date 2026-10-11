"""
The shared search queue: one search at a time for every editor and both
research modes, queue places, automatic hand-over, failures, cancelling
and recovery. Research itself is replaced by a controllable fake.

    venv\\Scripts\\python -m unittest discover -s tests
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

import auth  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402
import pipeline  # noqa: E402
import projects  # noqa: E402


def wait_for(condition, timeout=5.0):

    end = time.time() + timeout

    while time.time() < end:
        if condition():
            return True
        time.sleep(0.02)

    return False


class FakeResearch:
    """
    Stands in for pipeline.research. Each job runs until the test lets it
    finish (or fail), and it stops at cancel checks like the real one.
    """

    def __init__(self):
        self.started = []
        self.release = {}
        self.fail = set()
        self.lock = threading.Lock()
        self.closing = False   # end of a test: every job finishes at once

    def gate(self, job_id):
        with self.lock:
            return self.release.setdefault(job_id, threading.Event())

    def __call__(self, job_id, cast_member_ids=None, intent_ids=None):

        self.started.append((job_id, cast_member_ids, intent_ids))

        gate = self.gate(job_id)

        while not gate.wait(0.02) and not self.closing:
            pipeline.check_cancelled(job_id)

        pipeline.check_cancelled(job_id)

        if job_id in self.fail:
            raise RuntimeError("source exploded")

        pipeline.update_job(job_id, status="done", phase="Done", finished_at=db.now())

    def finish(self, job_id):
        self.gate(job_id).set()


def status(job_id):
    return db.query_one("SELECT * FROM jobs WHERE id = ?", (job_id,))


class QueueTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):

        db.init_db()

        for name, admin, access in [("Admin Q", True, "both"), ("Ana", False, "both"),
                                    ("Ben", False, "detailed"), ("Cy", False, "then_now")]:
            auth.save_account(name, "password123", is_admin=admin)
            auth.set_research_access(name, access)

        cls.detailed = projects.create_project("Queue detailed", "script", projects.default_settings(), "Ben")
        cls.then_now = projects.create_project("Queue then now", "script", projects.default_settings(), "Cy",
                                               research_mode="then_now")

    def setUp(self):

        auth._failures.clear()

        # A clean queue for every test.
        self.fake = FakeResearch()
        patch = mock.patch.object(pipeline, "research", new=self.fake)
        patch.start()

        def stop():
            # Waiting jobs would start one after another as each ends.
            self.fake.closing = True
            self.assertTrue(wait_for(lambda: not pipeline._running), "queue drained")
            patch.stop()

        self.addCleanup(stop)

        db.execute("UPDATE jobs SET status = 'done' WHERE status IN ('queued', 'running')")

    def client(self, name):
        client = main.app.test_client()
        client.post("/login", data={"name": name, "password": "password123"})
        return client

    def running(self):
        return [r["id"] for r in db.query("SELECT id FROM jobs WHERE status = 'running' ORDER BY id")]


class OneAtATime(QueueTestCase):

    def test_others_wait_in_order_and_start_by_themselves(self):

        first = pipeline.start_job(self.detailed, "Ana")
        second = pipeline.start_job(self.then_now, "Ben", intent_ids={1})
        third = pipeline.start_job(self.detailed, "Cy", cast_member_ids={7})
        fourth = pipeline.start_job(self.then_now, "Ana", refresh=True)

        self.assertTrue(wait_for(lambda: self.fake.started))
        self.assertEqual(self.running(), [first])

        # Across editors and both research modes: #1, #2, #3.
        self.assertEqual([pipeline.queue_position(status(j)) for j in (second, third, fourth)], [1, 2, 3])

        self.fake.finish(first)

        self.assertTrue(wait_for(lambda: self.running() == [second]))
        self.assertEqual(status(first)["status"], "done")
        self.assertEqual([pipeline.queue_position(status(j)) for j in (third, fourth)], [1, 2])

        self.fake.finish(second)
        self.assertTrue(wait_for(lambda: self.running() == [third]))
        self.fake.finish(third)
        self.assertTrue(wait_for(lambda: self.running() == [fourth]))
        self.fake.finish(fourth)
        self.assertTrue(wait_for(lambda: status(fourth)["status"] == "done"))

        self.assertEqual([j for j, _, _ in self.fake.started], [first, second, third, fourth])

        # Each job searched exactly what it was started for.
        scopes = {j: (c, i) for j, c, i in self.fake.started}
        self.assertEqual(scopes[second], (None, {1}))
        self.assertEqual(scopes[third], ({7}, None))
        self.assertTrue(status(fourth)["refresh"])

    def test_the_same_search_twice_is_queued_once(self):

        first = pipeline.start_job(self.detailed, "Ana")
        waiting = pipeline.start_job(self.then_now, "Ana")

        self.assertEqual(pipeline.start_job(self.then_now, "Ben"), waiting)
        self.assertEqual(pipeline.start_job(self.detailed, "Ben"), first)
        self.assertNotEqual(pipeline.start_job(self.then_now, "Ben", intent_ids={3}), waiting)

    def test_a_failed_search_lets_the_next_one_start(self):

        first = pipeline.start_job(self.detailed, "Ana")
        second = pipeline.start_job(self.then_now, "Ben")

        self.fake.fail.add(first)
        self.fake.finish(first)

        self.assertTrue(wait_for(lambda: self.running() == [second]))
        self.assertEqual(status(first)["status"], "failed")
        self.assertIn("source exploded", status(first)["message"])


class Cancelling(QueueTestCase):

    def test_leaving_the_queue(self):

        first = pipeline.start_job(self.detailed, "Ana")
        second = pipeline.start_job(self.then_now, "Ben")
        third = pipeline.start_job(self.detailed, "Cy", intent_ids={5})

        self.assertTrue(pipeline.cancel_job(second, "Ben"))

        self.assertEqual(status(second)["status"], "cancelled")
        self.assertEqual(pipeline.queue_position(status(third)), 1, "everyone behind moves up")

        self.fake.finish(first)

        self.assertTrue(wait_for(lambda: self.running() == [third]))
        self.assertNotIn(second, [j for j, _, _ in self.fake.started], "a cancelled search never runs")

    def test_stopping_a_running_search(self):

        first = pipeline.start_job(self.detailed, "Ana")
        second = pipeline.start_job(self.then_now, "Ben")

        self.assertTrue(wait_for(lambda: self.fake.started))
        self.assertTrue(pipeline.cancel_job(first, "Ana"))

        self.assertTrue(wait_for(lambda: status(first)["status"] == "cancelled"))
        self.assertIn("Stopped by Ana", status(first)["message"])
        self.assertTrue(wait_for(lambda: self.running() == [second]))

    def test_a_finished_search_cannot_be_cancelled(self):

        first = pipeline.start_job(self.detailed, "Ana")
        self.fake.finish(first)
        self.assertTrue(wait_for(lambda: status(first)["status"] == "done"))

        self.assertFalse(pipeline.cancel_job(first, "Ana"))
        self.assertEqual(status(first)["status"], "done")

    def test_who_may_cancel(self):

        first = pipeline.start_job(self.detailed, "Ana")
        second = pipeline.start_job(self.detailed, "Ben", intent_ids={9})

        # Someone else's search: no.
        self.assertEqual(self.client("Cy").post(f"/jobs/{second}/cancel").status_code, 403)
        self.assertEqual(status(second)["status"], "queued")

        # Their own: yes.
        self.client("Ben").post(f"/jobs/{second}/cancel")
        self.assertEqual(status(second)["status"], "cancelled")

        # An admin: anyone's.
        self.client("Admin Q").post(f"/jobs/{first}/cancel")
        self.assertTrue(wait_for(lambda: status(first)["status"] == "cancelled"))


class Recovery(QueueTestCase):

    def test_restart_fails_the_running_search_and_keeps_the_queue(self):

        # As the database looks after the server stopped mid-search.
        running = db.insert("jobs", project_id=self.detailed, status="running", phase="Searching",
                            created_by="Ana", queued_at=db.now(), started_at=db.now())
        waiting = db.insert("jobs", project_id=self.then_now, status="queued", phase="Waiting in the queue",
                            created_by="Ben", queued_at=db.now())

        pipeline.recover_interrupted_jobs()

        self.assertEqual(status(running)["status"], "failed")
        self.assertIn("Retry", status(running)["message"])
        self.assertTrue(wait_for(lambda: self.running() == [waiting]), "the waiting search starts by itself")

    def test_a_dead_job_does_not_block_the_queue(self):

        # The database says "running" but no thread exists for it.
        ghost = db.insert("jobs", project_id=self.detailed, status="running", phase="Searching",
                          created_by="Ana", queued_at=db.now(), started_at=db.now())
        waiting = pipeline.start_job(self.then_now, "Ben")

        self.assertEqual(status(waiting)["status"], "running", "the ghost doesn't count against the limit")

        pipeline.check_job(status(ghost))
        self.assertEqual(status(ghost)["status"], "failed")

    def test_real_research_stops_at_a_cancel_check(self):
        """Not the fake: the real pipeline.research honours a stop request."""

        job_id = db.insert("jobs", project_id=self.detailed, status="running", phase="Starting",
                           created_by="Ana", started_at=db.now())

        pipeline._cancelled.add(job_id)

        with mock.patch.object(pipeline, "research", new=self.real_research):
            pipeline.run_job(job_id)

        self.assertEqual(status(job_id)["status"], "cancelled")
        self.assertNotIn(job_id, pipeline._cancelled)

    real_research = staticmethod(pipeline.research)


class WhatEditorsSee(QueueTestCase):

    def test_job_page_and_api_show_the_queue_place(self):

        pipeline.start_job(self.detailed, "Ana")
        pipeline.start_job(self.detailed, "Ana", intent_ids={1})
        mine = pipeline.start_job(self.then_now, "Ana")

        client = self.client("Ana")

        data = client.get(f"/api/jobs/{mine}").get_json()

        self.assertEqual((data["status"], data["queue_position"], data["running_ahead"]), ("queued", 2, 1))
        self.assertTrue(data["can_cancel"])

        html = client.get(f"/jobs/{mine}").get_data(as_text=True)
        self.assertIn('You are <span id="queue-position-text">#2</span> in the queue', html)
        self.assertIn("1 waiting ahead of you", html)
        self.assertIn("Leave the queue", html)

    def test_queue_page_lists_everyone_without_leaking_project_names(self):

        pipeline.start_job(self.detailed, "Ben")
        pipeline.start_job(self.then_now, "Cy")

        ben = self.client("Ben").get("/queue").get_data(as_text=True)

        self.assertIn("Queue detailed", ben)
        self.assertNotIn("Queue then now", ben, "Ben has no Then & Now access")
        self.assertIn("A project you don&#39;t have access to", ben)
        self.assertIn("#1", ben)

        both = self.client("Ana").get("/queue").get_data(as_text=True)
        self.assertIn("Queue then now", both)

    def test_nav_shows_how_busy_the_queue_is(self):

        pipeline.start_job(self.detailed, "Ana")
        pipeline.start_job(self.then_now, "Ana")

        html = self.client("Ana").get("/").get_data(as_text=True)
        self.assertIn('title="1 running, 1 waiting"', html)

    def test_retry_searches_the_same_thing_again(self):

        job = pipeline.start_job(self.detailed, "Ana", intent_ids={42})
        pipeline.cancel_job(job, "Ana")
        self.assertTrue(wait_for(lambda: status(job)["status"] == "cancelled"))

        self.client("Ana").post(f"/jobs/{job}/retry")

        newest = db.query_one("SELECT * FROM jobs ORDER BY id DESC LIMIT 1")
        self.assertEqual(pipeline.scope_of(newest), (None, {42}))


if __name__ == "__main__":
    unittest.main()
