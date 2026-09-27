"""
Manual searches are filed under the person they are about.

    venv\\Scripts\\python -m unittest discover -s tests
"""

import os
import sys
import tempfile
import unittest

# A throwaway database; must be set before the backend modules load.
_tmp = tempfile.mkdtemp()
os.environ.setdefault("DATABASE_PATH", os.path.join(_tmp, "test.db"))

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

import db  # noqa: E402
import projects  # noqa: E402


class ManualSearchRouting(unittest.TestCase):

    @classmethod
    def setUpClass(cls):

        db.init_db()

        cls.project = projects.create_project("Buck Rogers", "script", projects.default_settings(), "")

        cls.cast = {}

        for position, (actor, character) in enumerate([
            ("Gil Gerard", "Buck Rogers"), ("Mel Blanc", "Twiki"), ("Jay Garner", "Admiral Asimov")
        ]):
            cls.cast[actor] = db.insert(
                "cast_members", project_id=cls.project, position=position, actor=actor,
                character=character, section_text="", notes_json="{}", enabled=1
            )

    def search(self, query, viewing="Jay Garner", person=""):

        member_id, intent_id = projects.add_manual_search(
            self.project, query, person, self.cast[viewing]
        )

        text = db.query_one("SELECT text FROM queries WHERE intent_id = ?", (intent_id,))["text"]
        actor = db.query_one("SELECT actor FROM cast_members WHERE id = ?", (member_id,))["actor"]

        return actor, text

    def test_named_cast_member_wins_over_the_page_being_viewed(self):
        """The reported bug: typed on Jay Garner's page, about Mel Blanc."""

        self.assertEqual(self.search("mel blanc love life"), ("Mel Blanc", "mel blanc love life"))

    def test_character_name_finds_the_actor(self):
        self.assertEqual(self.search("Buck Rogers wedding scene")[0], "Gil Gerard")

    def test_no_name_uses_the_viewed_person_and_adds_their_name(self):
        self.assertEqual(self.search("love life", viewing="Mel Blanc"), ("Mel Blanc", "Mel Blanc love life"))

    def test_someone_outside_the_cast_gets_their_own_entry(self):

        actor, text = self.search("Erin Gray 2026")

        self.assertEqual((actor, text), ("Erin Gray", "Erin Gray 2026"))
        self.assertNotIn(actor, self.cast)

    def test_typed_person_field_wins(self):
        self.assertEqual(self.search("Twiki voice actor", person="Mel Blanc")[0], "Mel Blanc")


if __name__ == "__main__":
    unittest.main()
