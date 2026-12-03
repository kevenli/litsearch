#!/usr/bin/env python3
"""
Download an EPUB using FanFicFare.

    python literotica_download.py --cookies cookies.txt \
        --user-agent "browser user agent" -o is_adult=true -u STORY_URL

The cookie file must be in Netscape/Mozilla cookies.txt format. Export it
from the browser session that can access the site, and use that browser's
user agent. Cookies may expire or be rejected by the site.
All other options are passed through to FanFicFare.
"""

import argparse
import http.cookiejar
import sys

from fanficfare import cli, exceptions


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Download with FanFicFare using an optional browser cookie jar.",
        add_help=False,
        allow_abbrev=False,
    )
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument(
        "--cookies", "--mozilla-cookies",
        help="Netscape-format cookies.txt exported from an authorized session",
    )
    parser.add_argument(
        "--user-agent",
        help="User agent from the session that exported the cookies",
    )
    options, fff_args = parser.parse_known_args(argv)

    if options.help:
        parser.print_help()
        print("\nFanFicFare options:")
        cli.main(["--help"])
        return 0

    if options.cookies:
        try:
            jar = http.cookiejar.MozillaCookieJar(options.cookies)
            jar.load(ignore_discard=True, ignore_expires=True)
        except (OSError, http.cookiejar.LoadError) as exc:
            parser.error(f"Cannot load cookies file: {exc}")
        fff_args.extend(["--mozilla-cookies", options.cookies])

    if options.user_agent:
        if "=" in options.user_agent:
            parser.error("--user-agent cannot contain '=' (FanFicFare option limitation)")
        fff_args.extend(["-o", f"user_agent={options.user_agent}"])

    if options.cookies or options.user_agent:
        fff_args.extend(["-o", "use_cloudscraper=false"])

    try:
        cli.main(fff_args)
    except exceptions.HTTPErrorFFF as exc:
        print(f"Download failed: {exc}", file=sys.stderr)
        if exc.status_code == 403:
            print(
                "The site rejected the request. Use a fresh cookies.txt and "
                "the matching browser user agent; cookies may also be bound "
                "to the original IP address.",
                file=sys.stderr,
            )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())