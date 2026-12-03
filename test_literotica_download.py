import contextlib
import io
import os
import tempfile
import unittest
from unittest.mock import patch

from fanficfare.exceptions import HTTPErrorFFF

import literotica_download


class DownloadTests(unittest.TestCase):
    def test_passes_cookies_user_agent_and_fanficfare_options(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "cookies.txt")
            with open(path, "w", encoding="utf-8") as file:
                file.write(
                    "# Netscape HTTP Cookie File\n"
                    ".literotica.com\tTRUE\t/\tTRUE\t2000000000\t"
                    "test_cookie\ttest_value\n"
                )
            with patch.object(literotica_download.cli, "main") as fanficfare:
                status = literotica_download.main([
                    "--cookies", path, "--user-agent", "ExampleBrowser/1.0",
                    "-o", "is_adult=true", "-u",
                    "https://www.literotica.com/s/example",
                ])

        self.assertEqual(status, 0)
        fanficfare.assert_called_once_with([
            "-o", "is_adult=true", "-u",
            "https://www.literotica.com/s/example",
            "--mozilla-cookies", path,
            "-o", "user_agent=ExampleBrowser/1.0",
            "-o", "use_cloudscraper=false",
        ])

    def test_invalid_cookie_file_fails_before_download(self):
        with patch.object(literotica_download.cli, "main") as fanficfare:
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exc:
                    literotica_download.main(["--cookies", "/nonexistent/cookies.txt"])
        self.assertEqual(exc.exception.code, 2)
        fanficfare.assert_not_called()

    def test_403_reports_cookie_guidance(self):
        error = HTTPErrorFFF(
            "https://www.literotica.com/s/example", 403, "Forbidden"
        )
        output = io.StringIO()
        with patch.object(literotica_download.cli, "main", side_effect=error):
            with contextlib.redirect_stderr(output):
                status = literotica_download.main([
                    "https://www.literotica.com/s/example"
                ])
        self.assertEqual(status, 1)
        self.assertIn("fresh cookies.txt", output.getvalue())


if __name__ == "__main__":
    unittest.main()
