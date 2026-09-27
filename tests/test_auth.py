"""
Editor accounts and sign-in.

    venv\\Scripts\\python -m unittest discover -s tests
"""

import os
import sys
import tempfile
import unittest

# A throwaway database; must be set before the backend modules load.
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

import auth  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402


class SignIn(unittest.TestCase):

    def setUp(self):

        db.init_db()
        db.execute("DELETE FROM editors")
        auth._failures.clear()

        main.app.config["TESTING"] = True
        self.client = main.app.test_client()

    def login(self, name, password, client=None):
        return (client or self.client).post("/login", data={"name": name, "password": password})

    def test_first_visit_asks_for_the_admin_account(self):

        response = self.client.get("/")
        self.assertIn("/setup", response.headers["Location"])

        response = self.client.post("/setup", data={"name": "Aaryansh", "password": "longenough1", "confirm": "longenough1"})
        self.assertIn("/team", response.headers["Location"])
        self.assertTrue(auth.get_editor("Aaryansh")["is_admin"])

        # Setup is closed once an account exists.
        self.assertIn("/login", main.app.test_client().get("/setup").headers["Location"])

    def test_pages_require_sign_in(self):

        auth.save_account("Priya", "password123")

        self.assertIn("/login", self.client.get("/projects/new").headers["Location"])
        self.assertEqual(self.client.get("/api/jobs/1").status_code, 401)
        self.assertEqual(self.client.get("/healthz").status_code, 200)

    def test_correct_and_wrong_passwords(self):

        auth.save_account("Priya", "password123")

        self.assertIn("Wrong name or password", self.login("Priya", "nope").get_data(as_text=True))
        self.assertEqual(self.login("Priya", "password123").status_code, 302)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_editors_cannot_open_the_team_page(self):

        auth.save_account("Admin", "password123", is_admin=True)
        auth.save_account("Priya", "password123")

        self.login("Priya", "password123")

        self.assertEqual(self.client.get("/team").status_code, 403)

    def test_removed_access_signs_the_editor_out(self):

        auth.save_account("Admin", "password123", is_admin=True)
        auth.save_account("Priya", "password123")

        self.login("Priya", "password123")
        self.assertEqual(self.client.get("/").status_code, 200)

        auth.set_flags("Priya", active=False)

        self.assertIn("/login", self.client.get("/").headers["Location"])
        self.assertEqual(self.login("Priya", "password123").status_code, 200)

    def test_last_admin_cannot_be_removed(self):

        auth.save_account("Admin", "password123", is_admin=True)
        self.login("Admin", "password123")

        response = self.client.post("/team", data={"action": "deactivate", "name": "Admin"})

        self.assertIn("at least one active admin", response.get_data(as_text=True))
        self.assertTrue(auth.get_editor("Admin")["active"])

    def test_repeated_failures_pause_sign_in(self):

        auth.save_account("Priya", "password123")

        for _ in range(auth.MAX_FAILURES):
            self.login("Priya", "wrong-guess")

        response = self.login("Priya", "password123")

        self.assertIn("Too many failed attempts", response.get_data(as_text=True))

    def test_passwords_are_not_stored_in_plain_text(self):

        auth.save_account("Priya", "password123")

        self.assertNotIn("password123", auth.get_editor("Priya")["password_hash"])

    def test_admin_from_environment(self):

        os.environ["ADMIN_USERNAME"], os.environ["ADMIN_PASSWORD"] = "Owner", "owner-password"

        try:
            auth.bootstrap_admin()
        finally:
            del os.environ["ADMIN_USERNAME"], os.environ["ADMIN_PASSWORD"]

        self.assertTrue(auth.authenticate("Owner", "owner-password")["is_admin"])

    def test_login_redirect_stays_on_this_site(self):

        auth.save_account("Priya", "password123")

        response = self.client.post(
            "/login", data={"name": "Priya", "password": "password123", "next": "//evil.example/x"}
        )

        self.assertEqual(response.headers["Location"], "/")


if __name__ == "__main__":
    unittest.main()
