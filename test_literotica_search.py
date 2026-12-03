import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from bs4 import BeautifulSoup

from literotica_search import LiteroticaSearcher, main, save_csv


class CategorySearchTests(unittest.TestCase):
    def setUp(self):
        self.form = BeautifulSoup(
            '<form action=""><input name="type" value="story">'
            '<input name="query" placeholder="Search for Stories"></form>',
            "html.parser",
        ).form
        self.searcher = LiteroticaSearcher()

    def test_search_submits_category_filter(self):
        form_response = Mock(
            text=str(self.form), url="https://search.literotica.com/"
        )
        results_response = Mock(text="")
        self.searcher.session.get = Mock(
            side_effect=[form_response, results_response]
        )

        with contextlib.redirect_stdout(io.StringIO()):
            self.searcher.search("romance", "Romance", page=2)

        self.assertEqual(self.searcher.session.get.call_count, 2)
        params = self.searcher.session.get.call_args.kwargs["params"]
        self.assertEqual(params, {
            "type": "story", "query": "romance", "categories": "15", "page": "2"
        })

    def test_date_posted_sort_uses_site_sort_parameters(self):
        form = BeautifulSoup(
            '<form><input name="query">'
            '<input name="sort" value="relevancy">'
            '<input name="sortOrder" value="asc"></form>',
            "html.parser",
        ).form

        data = self.searcher.build_form_data(
            form, "romance", None, 1, sort_by="date_posted"
        )

        self.assertEqual(data["sort"], "date")
        self.assertEqual(data["sortOrder"], "desc")

    def test_favorite_count_sort_orders_results_descending(self):
        results = [
            {"id": "few", "title": "Few", "favorite_count": 2},
            {"id": "many", "title": "Many", "favorite_count": 10},
            {"id": "none", "title": "None", "favorite_count": 0},
        ]
        self.searcher.get_search_form = Mock(
            return_value=("https://search.literotica.com/", self.form)
        )
        self.searcher.session.get = Mock(return_value=Mock(text=""))
        self.searcher.extract_results = Mock(return_value=results)

        with contextlib.redirect_stdout(io.StringIO()):
            sorted_results = self.searcher.search(
                "romance", sort_by="favorite_count"
            )

        self.assertEqual(
            [story["id"] for story in sorted_results],
            ["many", "few", "none"],
        )

    def test_category_alias_and_case_insensitivity(self):
        data = self.searcher.build_form_data(self.form, "test", "lesbian", 1)
        self.assertEqual(data["categories"], "11")

    def test_missing_and_invalid_categories(self):
        data = self.searcher.build_form_data(self.form, "test", None, 1)
        self.assertNotIn("categories", data)
        with self.assertRaisesRegex(ValueError, "Unknown story category"):
            self.searcher.build_form_data(self.form, "test", "invalid", 1)


class ResultOutputTests(unittest.TestCase):
    def test_extract_exact_favorite_counts(self):
        state = json.dumps({
            "search": {"list": [
                {"url": "first-story", "favorite_count": 1234},
                {"url": "second-story", "favorite_count": 0},
            ]},
            "description": "It's a backslash: \\",
        })
        state = state.replace("\\", "\\\\").replace("'", "\\'")
        html = (
            '<a href="/s/first-story">First title</a>'
            '<a href="/s/first-story">Duplicate</a>'
            '<a href="/s/second-story">Second title</a>'
            f"<script>var state='{state}'</script>"
        )
        results = LiteroticaSearcher.extract_results(html)
        self.assertEqual(
            [(story["id"], story["favorite_count"]) for story in results],
            [("first-story", 1234), ("second-story", 0)],
        )

    def test_missing_favorite_metadata_is_reported(self):
        with self.assertRaisesRegex(RuntimeError, "metadata is missing"):
            LiteroticaSearcher.extract_results('<a href="/s/story">Title</a>')

        html = (
            '<a href="/s/story">Title</a>'
            """<script>var state='{"search":{"list":[]}}'</script>"""
        )
        with self.assertRaisesRegex(RuntimeError, "Favorite count missing"):
            LiteroticaSearcher.extract_results(html)

    def test_cli_format_and_csv_columns(self):
        results = [{
            "id": "story-id",
            "title": "A title",
            "url": "https://www.literotica.com/s/story-id",
            "favorite_count": 42,
        }]
        output = io.StringIO()
        with patch("sys.argv", [
            "literotica_search.py", "-k", "test",
            "--sort-by", "favorite_count",
        ]), \
             patch.object(
                 LiteroticaSearcher, "search", return_value=results
             ) as search_mock, \
             contextlib.redirect_stdout(output):
            main()
        search_mock.assert_called_once_with(
            keyword="test",
            category=None,
            page=1,
            sort_by="favorite_count",
        )
        self.assertIn("A title | story-id | (42)\n", output.getvalue())

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "results.csv")
            save_csv(results, path)
            with open(path, newline="", encoding="utf-8-sig") as file:
                self.assertEqual(list(csv.DictReader(file)), [{
                    "id": "story-id",
                    "title": "A title",
                    "url": "https://www.literotica.com/s/story-id",
                }])


if __name__ == "__main__":
    unittest.main()
