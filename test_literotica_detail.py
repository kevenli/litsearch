import contextlib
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

from fanficfare import adapters, configurable, exceptions
from fanficfare.fetchers.base_fetcher import FetcherResponse

import literotica_detail
import persistent_cookies


class DetailTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        patcher = patch.object(literotica_detail, "COOKIE_PATH", Path(directory.name) / ".cookies")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.story = Mock()
        values = {
            "title": "A story",
            "author": "An author",
            "status": "Completed",
            "datePublished": "2006-03-03",
            "dateUpdated": "2006-03-04",
            "description": "<p>A short &amp; useful summary.</p>",
            "site": "literotica.com",
            "averrating": "4.34",
        }
        self.story.getMetadata.side_effect = lambda key, **kwargs: values.get(key)
        lists = {"category": ["Romance"], "eroticatags": ["One", "Two"]}
        self.story.getList.side_effect = lambda key, **kwargs: lists[key]
        self.story.getChapterCount.return_value = 1
        self.adapter = Mock()
        self.adapter.getStoryMetadataOnly.return_value = self.story

    def test_story_id_and_urls(self):
        self.assertEqual(
            literotica_detail.story_url("story-id"),
            "https://www.literotica.com/s/story-id",
        )
        self.assertEqual(
            literotica_detail.story_url("https://literotica.com/s/story-id?page=2"),
            "https://www.literotica.com/s/story-id",
        )
        self.assertEqual(
            literotica_detail.story_url("https://www.literotica.com/series/se/123"),
            "https://www.literotica.com/series/se/123",
        )
        for invalid in (
            "https://literotica.com.evil.example/s/story",
            "https://evil.example/s/story",
            "https://user@www.literotica.com/s/story",
            "https://www.literotica.com/authors/name",
            "../story",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                literotica_detail.story_url(invalid)

    def test_fetch_metadata_only_and_configures_flaresolverr(self):
        with patch.object(literotica_detail.adapters, "getAdapter", return_value=self.adapter) as get_adapter:
            detail = literotica_detail.fetch_detail(
                "https://www.literotica.com/s/story-id", "http://localhost:9000/v1"
            )
        self.adapter.getStoryMetadataOnly.assert_called_once_with(get_cover=False)
        config = get_adapter.call_args.args[0]
        self.assertEqual(config.getConfig("flaresolverr_proxy_port"), "9000")
        self.assertTrue(config.getConfig("use_flaresolverr_proxy"))
        self.assertEqual(detail, {
            "title": "A story", "author": "An author", "category": ["Romance"],
            "status": "Completed", "published": "2006-03-03", "updated": "2006-03-04",
            "packaged": None, "chapters": 1, "publisher": "literotica.com",
            "summary": "A short & useful summary.", "erotica_tags": ["One", "Two"],
            "average_rating": 4.34,
        })

    def test_missing_published_does_not_invent_updated_date(self):
        original = self.story.getMetadata.side_effect
        self.story.getMetadata.side_effect = (
            lambda key, **kwargs: None if key == "datePublished" else original(key, **kwargs)
        )
        self.story.getMetadataRaw.return_value = "created"
        with patch.object(literotica_detail.adapters, "getAdapter", return_value=self.adapter):
            detail = literotica_detail.fetch_detail("https://www.literotica.com/s/story-id")
        self.assertIsNone(detail["updated"])

    def test_json_file_and_text_output(self):
        with patch.object(literotica_detail.adapters, "getAdapter", return_value=self.adapter):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "detail.json"
                status = literotica_detail.main(["story-id", "--format", "json", "-o", str(path)])
                detail = json.loads(path.read_text(encoding="utf-8"))
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                text_status = literotica_detail.main(["story-id"])
        self.assertEqual(status, 0)
        self.assertEqual(text_status, 0)
        self.assertEqual(detail["average_rating"], 4.34)
        self.assertIsNone(detail["packaged"])
        self.assertIn("Erotica Tags: One, Two", output.getvalue())
        self.assertIn("Average Rating: 4.34", output.getvalue())

    def test_errors_do_not_report_success(self):
        with patch.object(
            literotica_detail, "fetch_detail",
            side_effect=exceptions.FailedToDownload("service unavailable"),
        ), contextlib.redirect_stderr(io.StringIO()) as output:
            status = literotica_detail.main(["story-id"])
        self.assertEqual(status, 1)
        self.assertIn("service unavailable", output.getvalue())

        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as exc:
                literotica_detail.main(["story-id", "--flaresolverr-url", "http://localhost:8191/v1"])
        self.assertEqual(exc.exception.code, 2)


class CookiePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / ".cookies"

    def make_fetcher(self, proxy=False):
        url = "https://www.literotica.com/s/example"
        config = configurable.Configuration(adapters.getConfigSectionsFor(url), "epub")
        if proxy:
            config.add_section("overrides")
            config.set("overrides", "use_flaresolverr_proxy", "true")
        literotica_detail.configure_cookies(config, self.path)
        return config.get_fetcher()

    def test_direct_requests_persist_cookies_including_http_errors(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.headers.get("Cookie", ""))
                self.send_response(403 if self.path == "/two" else 200)
                if self.path == "/one":
                    self.send_header("Set-Cookie", "first=one; Path=/")
                elif self.path == "/two":
                    self.send_header("Set-Cookie", "second=two; Path=/")
                self.end_headers()

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        fetcher = self.make_fetcher()
        fetcher.do_request("GET", base + "/one")
        with self.assertRaises(exceptions.HTTPErrorFFF):
            fetcher.do_request("GET", base + "/two")
        self.make_fetcher().do_request("GET", base + "/three")

        self.assertIn("first=one", received[1])
        self.assertIn("first=one", received[2])
        self.assertIn("second=two", received[2])
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_flaresolverr_session_cookie_survives_new_fetcher(self):
        fetcher = self.make_fetcher(proxy=True)
        cookie = {
            "name": "clearance", "value": "test", "domain": ".literotica.com",
            "path": "/", "secure": True, "expires": -1,
        }
        solution = {
            "status": "ok",
            "solution": {
                "status": 200, "url": "https://www.literotica.com/s/example",
                "cookies": [cookie], "response": "ok",
            },
        }
        fetcher.super_request = Mock(return_value=FetcherResponse(b"", json=solution))
        fetcher.do_request("GET", "https://www.literotica.com/s/example")

        next_fetcher = self.make_fetcher(proxy=True)
        next_fetcher.super_request = Mock(return_value=FetcherResponse(b"", json=solution))
        next_fetcher.do_request("GET", "https://www.literotica.com/s/example")
        sent = next_fetcher.super_request.call_args.kwargs["json"]["cookies"]
        self.assertEqual([(c["name"], c["value"]) for c in sent], [("clearance", "test")])

    def test_invalid_or_symlink_cookie_file_fails(self):
        self.path.write_text("invalid cookies", encoding="utf-8")
        with self.assertRaises(OSError):
            self.make_fetcher()
        self.path.unlink()
        os.symlink("target", self.path)
        with self.assertRaisesRegex(ValueError, "not a regular file"):
            self.make_fetcher()

    def test_failed_cookie_write_is_reported_without_replacing_file(self):
        fetcher = self.make_fetcher(proxy=True)
        fetcher.super_request = Mock(return_value=FetcherResponse(b"", json={
            "status": "ok",
            "solution": {
                "status": 200, "url": "https://www.literotica.com/s/example",
                "cookies": [], "response": "ok",
            },
        }))
        self.path.write_text("original", encoding="utf-8")
        with patch.object(persistent_cookies.os, "replace", side_effect=OSError("disk error")):
            with self.assertRaisesRegex(OSError, "disk error"):
                fetcher.do_request("GET", "https://www.literotica.com/s/example")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "original")
        self.assertEqual(list(self.path.parent.glob(".cookies.*")), [])


if __name__ == "__main__":
    unittest.main()
