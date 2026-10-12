"""
Source modules, duplicate detection, identity decisions and parsing.

    venv\\Scripts\\python -m unittest discover -s tests
"""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend"))

from parser.script_parser import name_case, parse_cast_heading  # noqa: E402
from search.searxng_client import normalise_result, parse_resolution  # noqa: E402
from search.sources import (  # noqa: E402
    SOURCES_BY_ID, enabled_sources, get_source_site, normalise_source_settings
)
from verification import identity  # noqa: E402
from verification.duplicate_detection import group_duplicates, normalize_url  # noqa: E402


class Sources(unittest.TestCase):

    def test_priority_order_is_respected(self):

        settings = [
            {"id": "bing", "enabled": True},
            {"id": "google", "enabled": True},
            {"id": "reddit", "enabled": True},
            {"id": "pinterest", "enabled": False}
        ]

        self.assertEqual([s.id for s in enabled_sources(settings)], ["bing", "google", "reddit"])

    def test_new_sources_are_appended_disabled(self):

        settings = normalise_source_settings([{"id": "google", "enabled": True}, {"id": "gone", "enabled": True}])

        self.assertEqual(settings[0], {"id": "google", "enabled": True})
        self.assertNotIn("gone", [s["id"] for s in settings])
        self.assertEqual(len(settings), len(SOURCES_BY_ID))

    def test_query_adaptation_per_source(self):
        """44.14 / 44.16: same intent, source-specific phrasing."""

        query = "Caroline Catz Louisa Glasson"

        self.assertEqual(
            SOURCES_BY_ID["google"].adapt(query, ["then and now"]),
            'Caroline Catz Louisa Glasson -"then and now"'
        )
        self.assertEqual(SOURCES_BY_ID["pinterest"].adapt(query, ["then and now"]), query)
        self.assertEqual(SOURCES_BY_ID["reddit"].adapt(query), f"{query} site:reddit.com")
        self.assertIn("site:dailymail.co.uk OR", SOURCES_BY_ID["news"].adapt(query))

    def test_result_normalisation(self):

        item = normalise_result({
            "img_src": "//live.staticflickr.com/1/2_c.jpg",
            "thumbnail_src": "//live.staticflickr.com/1/2_n.jpg",
            "url": "https://www.flickr.com/photos/x/2",
            "resolution": "542 x 800",
            "title": " Caroline Catz "
        })

        self.assertEqual(item["image_url"], "https://live.staticflickr.com/1/2_c.jpg")
        self.assertEqual((item["width"], item["height"]), (542, 800))
        self.assertEqual(item["title"], "Caroline Catz")
        self.assertEqual(parse_resolution("2000�1125"), (2000, 1125))
        self.assertEqual(parse_resolution("281×420"), (281, 420))

    def test_unreachable_message_says_what_to_fix(self):

        from search import searxng_client as client

        saved = client.HOSTED, client.SEARXNG_URL

        try:
            client.HOSTED, client.SEARXNG_URL = True, "http://localhost:8080/search"
            self.assertIn("add the variable SEARXNG_URL", client.unreachable_reason())

            client.SEARXNG_URL = "http://searxng.railway.internal:8080/search"
            self.assertIn("named exactly 'searxng'", client.unreachable_reason())

            client.HOSTED, client.SEARXNG_URL = False, "http://localhost:8080/search"
            self.assertIn("Start Docker Desktop", client.unreachable_reason())
        finally:
            client.HOSTED, client.SEARXNG_URL = saved

    def test_site_names(self):
        self.assertEqual(get_source_site("https://uk.pinterest.com/pin/1"), "Pinterest")
        self.assertEqual(get_source_site("https://m.imdb.com/name/nm1"), "IMDb")
        self.assertEqual(get_source_site("https://www.dailymail.co.uk/x"), "dailymail.co.uk")


class Duplicates(unittest.TestCase):

    def test_size_variants_share_a_key(self):

        self.assertEqual(
            normalize_url("https://i.pinimg.com/236x/ab/cd/photo.jpg"),
            normalize_url("https://i.pinimg.com/originals/ab/cd/photo.jpg")
        )
        self.assertEqual(
            normalize_url("https://site.com/wp/photo-300x200.jpg"),
            normalize_url("https://www.site.com/wp/photo.jpg")
        )

    def test_same_photo_from_several_sites_is_one_group(self):

        items = [
            {"id": 1, "image_url": "https://a.com/1.jpg", "dhash": "f0f0f0f0f0f0f0f0"},
            {"id": 2, "image_url": "https://b.com/copy.jpg", "dhash": "f0f0f0f0f0f0f0f1"},
            {"id": 3, "image_url": "https://c.com/other.jpg", "dhash": "0f0f0f0f0f0f0f0f"},
            {"id": 4, "image_url": "https://a.com/1.jpg?w=300", "dhash": None}
        ]

        groups = group_duplicates(items)

        self.assertEqual(groups[1], groups[2])
        self.assertEqual(groups[1], groups[4])
        self.assertNotEqual(groups[1], groups[3])

    def test_blank_images_are_not_merged(self):

        items = [
            {"id": 1, "image_url": "https://a.com/1.jpg", "dhash": "0000000000000000"},
            {"id": 2, "image_url": "https://b.com/2.jpg", "dhash": "0000000000000000"}
        ]

        groups = group_duplicates(items)

        self.assertNotEqual(groups[1], groups[2])


def unit(vector):
    vector = np.asarray(vector, dtype=np.float32)
    return vector / np.linalg.norm(vector)


class Identity(unittest.TestCase):

    def setUp(self):

        rng = np.random.default_rng(1)

        self.actor = unit(rng.normal(size=128))
        self.stranger = unit(rng.normal(size=128))

        # Photos of one person: small variations around one face (cosine ~0.9).
        def near(base):
            return unit(base + rng.normal(size=128) / np.sqrt(128) * 0.4)

        pool = [
            {"category": "current", "meta_score": 5, "faces": near(self.actor)[None, :], "face_px": [120]}
            for _ in range(5)
        ] + [
            {"category": "current", "meta_score": 5, "faces": self.stranger[None, :], "face_px": [120]}
        ]

        self.references = identity.build_references(pool)

    def candidate(self, faces, sizes, category="current", meta=0):
        return {"category": category, "meta_score": meta, "faces": np.vstack(faces), "face_px": sizes}

    def test_reference_is_the_dominant_face(self):
        self.assertIsNotNone(self.references["now"])
        self.assertIsNone(self.references["then"])

    def test_matching_face_is_verified(self):
        status, _, _ = identity.decide(self.candidate([self.actor], [100]), self.references)
        self.assertEqual(status, "verified")

    def test_clear_different_face_is_rejected(self):
        status, _, _ = identity.decide(self.candidate([self.stranger], [100]), self.references)
        self.assertEqual(status, "rejected")

    def test_tiny_faces_never_remove_an_image(self):
        status, _, _ = identity.decide(self.candidate([self.stranger], [20]), self.references)
        self.assertEqual(status, "uncertain")

    def test_couple_photo_is_not_removed(self):
        status, _, _ = identity.decide(
            self.candidate([self.stranger, unit(np.ones(128))], [100, 90], category="relationship"),
            self.references
        )
        self.assertEqual(status, "uncertain")

    def test_no_face_falls_back_to_caption(self):
        empty = {"category": "current", "meta_score": 5, "faces": np.zeros((0, 128)), "face_px": []}
        self.assertEqual(identity.decide(empty, self.references)[0], "name_match")


class Parsing(unittest.TestCase):

    def test_cast_heading_formats(self):

        self.assertEqual(parse_cast_heading("CAROLINE CATZ as LOUISA GLASSON")["actor"], "Caroline Catz")
        self.assertEqual(parse_cast_heading("IAN McNEICE as BERT LARGE")["actor"], "Ian McNeice")
        self.assertEqual(parse_cast_heading("WOODY HARRELSON — Haymitch Abernathy")["character"], "Haymitch Abernathy")
        self.assertEqual(parse_cast_heading("John McCook (Eric Forrester)")["actor"], "John McCook")

    def test_hyphenated_names_stay_whole(self):

        heading = parse_cast_heading("WILFRID HYDE-WHITE — Dr. Goodfellow")

        self.assertEqual((heading["actor"], heading["character"]), ("Wilfrid Hyde-White", "Dr. Goodfellow"))
        self.assertEqual(parse_cast_heading("WILFRID HYDE-WHITE - Dr. Goodfellow")["actor"], "Wilfrid Hyde-White")

    def test_word_counts_and_timings_are_not_part_of_the_name(self):
        """Seen in a real script: "Catherine Rollins (111 words)" became the character."""

        for heading in (
            "MICHELLE BORTH as CATHERINE ROLLINS (111 words)",
            "Michelle Borth — Catherine Rollins (111 words)",
            "Michelle Borth (Catherine Rollins) (111 words)",
            "MICHELLE BORTH as Catherine Rollins [~45 sec]",
            "Michelle Borth - Catherine Rollins - 120 words",
            "Michelle Borth as Catherine Rollins (2 min read)"
        ):
            parsed = parse_cast_heading(heading)
            self.assertEqual((parsed["actor"], parsed["character"]), ("Michelle Borth", "Catherine Rollins"), heading)

    def test_title_lines_are_not_cast(self):
        self.assertIsNone(parse_cast_heading("DOC MARTIN (2004)"))
        self.assertIsNone(parse_cast_heading("Rowan & Martin's Laugh-In (TV Series 1967–1973)"))

    def test_name_case(self):
        self.assertEqual(name_case("HEATHER O'ROURKE"), "Heather O'Rourke")
        self.assertEqual(name_case("Stanley Tucci"), "Stanley Tucci")


if __name__ == "__main__":
    unittest.main()
