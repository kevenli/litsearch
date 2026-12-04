import contextlib
import csv
import io
import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from bs4 import BeautifulSoup

import persistent_cookies
from literotica_search import FLARESOLVERR_URL, LiteroticaSearcher, main, save_csv


class CookiePathTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cookie_path = Path(directory.name) / ".cookies"
        patcher = patch("literotica_search.COOKIE_PATH", self.cookie_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.personal_ini = Path(directory.name) / "personal.ini"
        patcher = patch("literotica_search.PERSONAL_INI_PATH", self.personal_ini)
        patcher.start()
        self.addCleanup(patcher.stop)


class CategorySearchTests(CookiePathTestCase):
    def setUp(self):
        super().setUp()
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

    def test_vote_score_sort_submits_site_parameters_and_preserves_order(self):
        form_response = Mock(
            text=str(self.form), url="https://search.literotica.com/"
        )
        results_response = Mock(text="")
        self.searcher.session.get = Mock(
            side_effect=[form_response, results_response]
        )
        results = [
            {"id": "first", "favorite_count": 1},
            {"id": "second", "favorite_count": 100},
        ]
        self.searcher.extract_results = Mock(return_value=results)

        with contextlib.redirect_stdout(io.StringIO()):
            actual = self.searcher.search("romance", "Romance", page=2, sort_by="vote_score")

        params = self.searcher.session.get.call_args.kwargs["params"]
        self.assertEqual(params, {
            "type": "story", "query": "romance", "categories": "15",
            "page": "2", "sort": "vote", "sortOrder": "desc",
        })
        self.assertEqual(actual, results)

    def test_vote_score_sort_submits_post_form(self):
        form = BeautifulSoup(
            '<form method="post" action="/search"><input name="query"></form>',
            "html.parser",
        ).form
        self.searcher.get_search_form = Mock(
            return_value=("https://search.literotica.com/", form)
        )
        self.searcher.session.post = Mock(return_value=Mock(text=""))

        with contextlib.redirect_stdout(io.StringIO()):
            self.searcher.search("romance", sort_by="vote_score")

        self.assertEqual(self.searcher.session.post.call_args.kwargs["data"], {
            "query": "romance", "page": "1", "sort": "vote", "sortOrder": "desc",
        })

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


class ResultOutputTests(CookiePathTestCase):
    def test_cli_accepts_vote_score_sort(self):
        with patch("sys.argv", [
            "literotica_search.py", "-k", "test", "--sort-by", "vote_score",
        ]), patch.object(
            LiteroticaSearcher, "search", return_value=[]
        ) as search_mock, contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(search_mock.call_args.kwargs["sort_by"], "vote_score")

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
        }, {
            "id": "zero",
            "title": "No favorites",
            "url": "https://www.literotica.com/s/zero",
            "favorite_count": 0,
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
                    "favourite_count": "42",
                }, {
                    "id": "zero",
                    "title": "No favorites",
                    "url": "https://www.literotica.com/s/zero",
                    "favourite_count": "0",
                }])

    def test_cli_loads_browser_cookies_and_user_agent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cookies.txt")
            with open(path, "w", encoding="utf-8") as file:
                file.write(
                    "# Netscape HTTP Cookie File\n"
                    ".literotica.com\tTRUE\t/\tTRUE\t4102444800\t"
                    "test_cookie\ttest_value\n"
                )
            searcher = LiteroticaSearcher()
            searcher.search = Mock(return_value=[])
            with patch("sys.argv", [
                "literotica_search.py", "-k", "test",
                "--cookies", path, "--user-agent", "ExampleBrowser/1.0",
            ]), patch(
                "literotica_search.LiteroticaSearcher", return_value=searcher
            ), contextlib.redirect_stdout(io.StringIO()):
                main()

        prepared = searcher.session.prepare_request(
            requests.Request("GET", "https://search.literotica.com/")
        )
        self.assertEqual(prepared.headers["Cookie"], "test_cookie=test_value")
        self.assertEqual(prepared.headers["User-Agent"], "ExampleBrowser/1.0")

    def test_invalid_cookie_file_fails_before_search(self):
        searcher = LiteroticaSearcher()
        searcher.search = Mock()
        with patch("sys.argv", [
            "literotica_search.py", "-k", "test", "--cookies", "/nonexistent/cookies.txt",
        ]), patch(
            "literotica_search.LiteroticaSearcher", return_value=searcher
        ), contextlib.redirect_stderr(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as exc:
                main()
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("Cannot load cookies file", output.getvalue())
        searcher.search.assert_not_called()

    def test_403_reports_cookie_guidance(self):
        response = requests.Response()
        response.status_code = 403
        error = requests.HTTPError("403 Forbidden", response=response)
        output = io.StringIO()
        with patch("sys.argv", ["literotica_search.py", "-k", "test"]), \
             patch.object(LiteroticaSearcher, "search", side_effect=error), \
             contextlib.redirect_stderr(output):
            with self.assertRaises(SystemExit) as exc:
                main()
        self.assertEqual(exc.exception.code, 1)
        self.assertIn("fresh cookies.txt", output.getvalue())


class FlareSolverrTests(CookiePathTestCase):
    def setUp(self):
        super().setUp()
        self.searcher = LiteroticaSearcher()
        self.searcher.flaresolverr_url = FLARESOLVERR_URL

    @staticmethod
    def service_response(payload):
        return Mock(json=Mock(return_value=payload))

    def test_search_uses_one_session_and_destroys_it(self):
        form = '<form action="/search"><input name="query"></form>'
        self.searcher.solver_session.post = Mock(side_effect=[
            self.service_response({"status": "ok", "session": "session-id"}),
            self.service_response({"status": "ok", "solution": {
                "status": 200, "url": "https://search.literotica.com/",
                "response": form, "cookies": [],
            }}),
            self.service_response({"status": "ok", "solution": {
                "status": 200, "url": "https://search.literotica.com/search",
                "response": "", "cookies": [],
            }}),
            self.service_response({"status": "ok"}),
        ])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.searcher.search("hello world", page=2), [])

        calls = self.searcher.solver_session.post.call_args_list
        self.assertEqual(calls[0].kwargs["json"], {"cmd": "sessions.create"})
        self.assertEqual(calls[1].kwargs["json"]["session"], "session-id")
        self.assertEqual(calls[1].kwargs["json"]["cmd"], "request.get")
        self.assertEqual(calls[2].kwargs["json"]["url"],
                         "https://search.literotica.com/search?query=hello+world&page=2")
        self.assertEqual(calls[2].kwargs["json"]["session"], "session-id")
        self.assertEqual(calls[3].kwargs["json"],
                         {"cmd": "sessions.destroy", "session": "session-id"})
        self.assertIsNone(self.searcher.flaresolverr_session)

    def test_post_form_and_failure_cleanup(self):
        form = '<form method="post"><input name="query"></form>'
        self.searcher.solver_session.post = Mock(side_effect=[
            self.service_response({"status": "ok", "session": "session-id"}),
            self.service_response({"status": "ok", "solution": {
                "status": 200, "url": "https://search.literotica.com/",
                "response": form, "cookies": [],
            }}),
            self.service_response({"status": "error", "message": "challenge failed"}),
            self.service_response({"status": "ok"}),
        ])
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "challenge failed"):
                self.searcher.search("hello world")
        calls = self.searcher.solver_session.post.call_args_list
        self.assertEqual(calls[2].kwargs["json"]["cmd"], "request.post")
        self.assertEqual(calls[2].kwargs["json"]["postData"], "query=hello+world&page=1")
        self.assertEqual(calls[3].kwargs["json"]["cmd"], "sessions.destroy")

    def test_http_failure_from_target_is_reported(self):
        self.searcher.solver_session.post = Mock(return_value=self.service_response({
            "status": "ok", "solution": {
                "status": 403, "url": "https://search.literotica.com/",
                "response": "Forbidden", "cookies": [],
            },
        }))
        with self.assertRaises(requests.HTTPError):
            self.searcher.get_search_form()

    def test_service_http_error_includes_flaresolverr_message(self):
        response = self.service_response({
            "status": "error", "message": "challenge failed",
        })
        response.raise_for_status.side_effect = requests.HTTPError("500 Server Error")
        self.searcher.solver_session.post = Mock(return_value=response)
        with self.assertRaisesRegex(RuntimeError, "challenge failed"):
            self.searcher.get_search_form()

    def test_cli_enables_flaresolverr_and_rejects_browser_options(self):
        self.searcher.search = Mock(return_value=[])
        self.searcher.flaresolverr_url = None
        with patch("sys.argv", [
            "literotica_search.py", "-k", "test", "--use_flaresolverr_proxy",
            "--flaresolverr-url", "http://localhost:8191/v1",
        ]), patch(
            "literotica_search.LiteroticaSearcher", return_value=self.searcher
        ), contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(self.searcher.flaresolverr_url, "http://localhost:8191/v1")

        with patch("sys.argv", [
            "literotica_search.py", "-k", "test", "--use-flaresolverr-proxy",
            "--user-agent", "ExampleBrowser/1.0",
        ]), contextlib.redirect_stderr(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as exc:
                main()
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("cannot be combined", output.getvalue())

    def test_cli_uses_personal_ini_and_site_precedence(self):
        self.personal_ini.write_text(
            "[defaults]\n"
            "is_adult:true\n"
            "output_filename: output/${title}-${siteabbrev}_${storyId}${formatext}\n"
            "use_flaresolverr_proxy:true\n"
            "flaresolverr_proxy_address:localhost\n"
            "flaresolverr_proxy_port:8191\n"
            "[literotica.com]\n"
            "flaresolverr_proxy_protocol:https\n"
            "flaresolverr_proxy_port:9000\n",
            encoding="utf-8",
        )
        self.searcher.search = Mock(return_value=[])
        with patch("sys.argv", ["literotica_search.py", "-k", "test"]), patch(
            "literotica_search.LiteroticaSearcher", return_value=self.searcher
        ), contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(self.searcher.flaresolverr_url, "https://localhost:9000/v1")

    def test_cli_options_override_personal_ini(self):
        self.personal_ini.write_text(
            "[defaults]\nuse_flaresolverr_proxy:true\n"
            "flaresolverr_proxy_address:localhost\nflaresolverr_proxy_port:8191\n",
            encoding="utf-8",
        )
        self.searcher.search = Mock(return_value=[])
        with patch("sys.argv", [
            "literotica_search.py", "-k", "test",
            "--flaresolverr-url", "http://localhost:9000/v1",
        ]), patch(
            "literotica_search.LiteroticaSearcher", return_value=self.searcher
        ), contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(self.searcher.flaresolverr_url, "http://localhost:9000/v1")

        with patch("sys.argv", [
            "literotica_search.py", "-k", "test", "--no-use-flaresolverr-proxy",
            "--user-agent", "ExampleBrowser/1.0",
        ]), patch(
            "literotica_search.LiteroticaSearcher", return_value=self.searcher
        ), contextlib.redirect_stdout(io.StringIO()):
            self.searcher.flaresolverr_url = None
            main()
        self.assertIsNone(self.searcher.flaresolverr_url)
        self.assertEqual(self.searcher.session.headers["User-Agent"], "ExampleBrowser/1.0")

    def test_false_config_and_explicit_enable(self):
        self.personal_ini.write_text(
            "[defaults]\nuse_flaresolverr_proxy:false\n",
            encoding="utf-8",
        )
        self.searcher.search = Mock(return_value=[])
        self.searcher.flaresolverr_url = None
        with patch("sys.argv", ["literotica_search.py", "-k", "test"]), patch(
            "literotica_search.LiteroticaSearcher", return_value=self.searcher
        ), contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertIsNone(self.searcher.flaresolverr_url)
        with patch("sys.argv", [
            "literotica_search.py", "-k", "test", "--use-flaresolverr-proxy",
        ]), patch(
            "literotica_search.LiteroticaSearcher", return_value=self.searcher
        ), contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(self.searcher.flaresolverr_url, "http://localhost:8191/v1")

    def test_explicit_enable_without_personal_ini_keeps_existing_default(self):
        self.searcher.flaresolverr_url = None
        self.searcher.search = Mock(return_value=[])
        with patch("sys.argv", [
            "literotica_search.py", "-k", "test", "--use-flaresolverr-proxy",
        ]), patch(
            "literotica_search.LiteroticaSearcher", return_value=self.searcher
        ), contextlib.redirect_stdout(io.StringIO()):
            main()
        self.assertEqual(self.searcher.flaresolverr_url, FLARESOLVERR_URL)

    def test_bad_config_is_reported_before_search(self):
        for contents in (
            "[defaults]\nuse_flaresolverr_proxy:maybe\n",
            "[defaults]\nuse_flaresolverr_proxy:true\nflaresolverr_proxy_port:not-a-port\n",
            "invalid ini",
        ):
            self.personal_ini.write_text(contents, encoding="utf-8")
            with self.subTest(contents=contents), patch(
                "sys.argv", ["literotica_search.py", "-k", "test"]
            ), patch("literotica_search.LiteroticaSearcher") as searcher, \
                 contextlib.redirect_stderr(io.StringIO()) as output:
                with self.assertRaises(SystemExit) as exc:
                    main()
                self.assertEqual(exc.exception.code, 2)
                self.assertIn("Invalid FlareSolverr configuration", output.getvalue())
                searcher.assert_not_called()

    def test_persists_solver_cookies_and_reuses_them_after_restart(self):
        returned_cookie = {
            "name": "clearance", "value": "test", "domain": ".literotica.com",
            "path": "/", "secure": True, "httpOnly": True, "expires": -1,
        }
        solution = {
            "status": "ok",
            "solution": {
                "status": 403, "url": "https://search.literotica.com/",
                "response": "Forbidden", "cookies": [returned_cookie],
            },
        }
        self.searcher.solver_session.post = Mock(return_value=self.service_response(solution))
        with self.assertRaises(requests.HTTPError):
            self.searcher.get_search_form()

        searcher = LiteroticaSearcher()
        searcher.flaresolverr_url = FLARESOLVERR_URL
        searcher.solver_session.post = Mock(return_value=self.service_response(solution))
        with self.assertRaises(requests.HTTPError):
            searcher.get_search_form()
        cookies = searcher.solver_session.post.call_args.kwargs["json"]["cookies"]
        self.assertEqual(len(cookies), 1)
        self.assertEqual(cookies[0]["name"], "clearance")
        self.assertEqual(cookies[0]["value"], "test")
        self.assertTrue(cookies[0]["secure"])
        self.assertTrue(cookies[0]["httpOnly"])
        self.assertNotIn("expires", cookies[0])

    def test_solver_sends_only_matching_unexpired_cookies(self):
        for cookie in [
            requests.cookies.create_cookie("matching", "1", domain=".literotica.com", path="/"),
            requests.cookies.create_cookie("other", "2", domain=".elsewhere.test", path="/"),
            requests.cookies.create_cookie("path", "3", domain=".literotica.com", path="/other"),
            requests.cookies.create_cookie("expired", "4", domain=".literotica.com", expires=1),
        ]:
            self.searcher.session.cookies.set_cookie(cookie)
        solution = {
            "status": "ok",
            "solution": {
                "status": 200, "url": "https://search.literotica.com/",
                "response": "", "cookies": [],
            },
        }
        self.searcher.solver_session.post = Mock(return_value=self.service_response(solution))
        self.searcher.request("GET", "https://search.literotica.com/")
        sent = self.searcher.solver_session.post.call_args.kwargs["json"]["cookies"]
        self.assertEqual([cookie["name"] for cookie in sent], ["matching"])

    def test_solver_removes_deleted_cookies_without_affecting_other_domains(self):
        for domain in (".literotica.com", ".elsewhere.test"):
            self.searcher.session.cookies.set_cookie(
                requests.cookies.create_cookie("token", "test", domain=domain, path="/")
            )
        self.searcher.solver_session.post = Mock(return_value=self.service_response({
            "status": "ok",
            "solution": {
                "status": 200, "url": "https://search.literotica.com/",
                "response": "", "cookies": [],
            },
        }))
        self.searcher.request("GET", "https://search.literotica.com/")
        restored = LiteroticaSearcher()
        self.assertEqual([cookie.domain for cookie in restored.session.cookies], [".elsewhere.test"])


class CookiePersistenceTests(CookiePathTestCase):
    def test_direct_redirects_and_errors_persist_cookies(self):
        received = []
        cookie_path = self.cookie_path

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append((self.headers.get("Cookie", ""), cookie_path.exists()))
                if self.path == "/one":
                    self.send_response(302)
                    self.send_header("Location", "/two")
                    self.send_header("Set-Cookie", "first=one; Path=/; HttpOnly")
                elif self.path == "/two":
                    self.send_response(403)
                    self.send_header("Set-Cookie", "second=two; Path=/")
                else:
                    self.send_response(200)
                self.end_headers()

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        searcher = LiteroticaSearcher()
        self.assertEqual(searcher.request("GET", url + "/one").status_code, 403)
        restored = LiteroticaSearcher()
        self.assertTrue(next(iter(restored.session.cookies)).has_nonstandard_attr("HTTPOnly"))
        restored.request("GET", url + "/three")
        self.assertTrue(received[1][1])
        self.assertIn("first=one", received[1][0])
        self.assertIn("first=one", received[2][0])
        self.assertIn("second=two", received[2][0])
        self.assertEqual(stat.S_IMODE(self.cookie_path.stat().st_mode), 0o600)

    def test_invalid_cookie_file_and_save_failures_are_reported(self):
        self.cookie_path.write_text("invalid", encoding="utf-8")
        with self.assertRaises(OSError):
            LiteroticaSearcher()
        self.cookie_path.unlink()
        searcher = LiteroticaSearcher()
        searcher.flaresolverr_url = FLARESOLVERR_URL
        searcher.solver_session.post = Mock(return_value=Mock(json=Mock(return_value={
            "status": "ok", "solution": {
                "status": 200, "url": "https://search.literotica.com/",
                "response": "", "cookies": [],
            },
        })))
        with patch.object(persistent_cookies.os, "replace", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                searcher.request("GET", "https://search.literotica.com/")
        self.assertEqual(list(self.cookie_path.parent.glob(".cookies.*")), [])


if __name__ == "__main__":
    unittest.main()
