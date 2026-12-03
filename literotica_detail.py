#!/usr/bin/env python3
"""
Show Literotica story metadata without creating an EPUB.

    python literotica_detail.py STORY_ID --format txt
    python literotica_detail.py STORY_URL --format json -o detail.json
    python literotica_detail.py STORY_ID --use-flaresolverr-proxy

FlareSolverr mode requires a running service at http://127.0.0.1:8191/v1
by default. Packaged is null/not available because no EPUB is created.
Cookies are stored in Netscape/Mozilla format in .cookies in the current
directory and reused on later requests and runs. Treat this file as sensitive;
cookies can expire.
"""

import argparse
import json
import logging
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup
import fanficfare
from fanficfare import adapters, configurable, exceptions
from fanficfare.adapters.adapter_literotica import LiteroticaSiteAdapter
from fanficfare.configurable import Configuration, 
import requests

from persistent_cookies import load_cookies, save_cookies


DEFAULT_FLARESOLVERR_URL = "http://127.0.0.1:8191/v1"
COOKIE_PATH = Path(".cookies")


def configure_cookies(configuration, path):
    fetcher = configuration.get_fetcher()
    jar = fetcher.get_cookiejar(mozilla=True)
    load_cookies(jar, path)

    original_request = fetcher.request

    def request_with_cookies(*args, **kwargs):
        jar.clear_expired_cookies()
        try:
            return original_request(*args, **kwargs)
        finally:
            save_cookies(jar, path)

    fetcher.request = request_with_cookies


def story_url(value):
    if re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        return f"https://www.literotica.com/s/{value}"

    parsed = urlparse(value)
    if (
        parsed.scheme not in ("http", "https")
        or parsed.username is not None
        or parsed.password is not None
        or parsed.hostname not in {"literotica.com", *LiteroticaSiteAdapter.getAcceptDomains()}
        or parsed.netloc.lower() != parsed.hostname
    ):
        raise ValueError("Expected a Literotica story ID or URL.")
    path = parsed.path.rstrip("/")
    if not re.fullmatch(r"/(?:[sip]/[a-zA-Z0-9_-]+|series/se/[a-zA-Z0-9_-]+)", path):
        raise ValueError("Expected a Literotica story or series URL.")
    host = "www.literotica.com" if parsed.hostname == "literotica.com" else parsed.hostname
    return f"https://{host}{path}"


def flaresolverr_options(url):
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid FlareSolverr port.") from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path != "/v1"
        or parsed.query
        or parsed.fragment
        or port == 0
    ):
        raise ValueError("FlareSolverr URL must be an HTTP(S) URL ending in /v1.")
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    return parsed.scheme, host, port or (443 if parsed.scheme == "https" else 80)


def fetch_detail(url, flaresolverr_url=None):
    configuration = configurable.Configuration(adapters.getConfigSectionsFor(url), "epub")
    configuration.read(str(Path(fanficfare.__file__).parent / "defaults.ini"))
    configuration.set("overrides", "is_adult", "true")
    configuration.set("overrides", "include_images", "false")
    configuration.set("overrides", "use_cloudscraper", "false")
    if flaresolverr_url:
        protocol, host, port = flaresolverr_options(flaresolverr_url)
        configuration.set("overrides", "use_flaresolverr_proxy", "true")
        configuration.set("overrides", "flaresolverr_proxy_protocol", protocol)
        configuration.set("overrides", "flaresolverr_proxy_address", host)
        configuration.set("overrides", "flaresolverr_proxy_port", str(port))

    configure_cookies(configuration, COOKIE_PATH)
    adapter = adapters.getAdapter(configuration, url)
    story = adapter.getStoryMetadataOnly(get_cover=False)
    title = story.getMetadata("title", removeallentities=True)
    author = story.getMetadata("author", removeallentities=True)
    if not title or not author:
        raise ValueError("Story metadata is missing its title or author.")
    published = story.getMetadata("datePublished")
    updated = story.getMetadata("dateUpdated")
    if not published and story.getMetadataRaw("dateUpdated") == story.getMetadataRaw("dateCreated"):
        updated = None
    description = story.getMetadata("description")
    summary = BeautifulSoup(description, "html.parser").get_text(" ", strip=True) if description else None
    rating = story.getMetadata("averrating")
    return {
        "title": title,
        "author": author,
        "category": story.getList("category", removeallentities=True),
        "status": story.getMetadata("status"),
        "published": published,
        "updated": updated,
        "packaged": None,
        "chapters": story.getChapterCount(),
        "publisher": story.getMetadata("site"),
        "summary": summary,
        "erotica_tags": story.getList("eroticatags", removeallentities=True),
        "average_rating": float(rating) if rating is not None and rating != "" else None,
    }


def format_text(detail):
    labels = (
        ("title", "Title"), ("author", "Author"), ("category", "Category"),
        ("status", "Status"), ("published", "Published"), ("updated", "Updated"),
        ("packaged", "Packaged"), ("chapters", "Chapters"), ("publisher", "Publisher"),
        ("summary", "Summary"), ("erotica_tags", "Erotica Tags"),
        ("average_rating", "Average Rating"),
    )
    lines = []
    for key, label in labels:
        value = detail[key]
        if isinstance(value, list):
            value = ", ".join(value)
        elif key == "average_rating" and value is not None:
            value = f"{value:.2f}"
        if value is None or value == "":
            value = "Not available"
        lines.append(f"{label}: {value}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Show Literotica story metadata.")
    parser.add_argument("story", help="Story ID or Literotica story/series URL")
    parser.add_argument("--format", choices=("txt", "json"), default="txt")
    parser.add_argument("-o", "--output", help="Output file (default: standard output)")
    parser.add_argument(
        "--use-flaresolverr-proxy", "--use_flaresolverr_proxy", action="store_true",
        help="Use a running FlareSolverr service",
    )
    parser.add_argument(
        "--flaresolverr-url", default=None,
        help=f"FlareSolverr API URL (default: {DEFAULT_FLARESOLVERR_URL})",
    )
    args = parser.parse_args(argv)
    if args.flaresolverr_url and not args.use_flaresolverr_proxy:
        parser.error("--flaresolverr-url requires --use-flaresolverr-proxy")
    try:
        url = story_url(args.story)
        proxy_url = (args.flaresolverr_url or DEFAULT_FLARESOLVERR_URL) if args.use_flaresolverr_proxy else None
        if proxy_url:
            flaresolverr_options(proxy_url)
    except ValueError as exc:
        parser.error(str(exc))

    logging.getLogger("fanficfare").setLevel(logging.WARNING)
    try:
        detail = fetch_detail(url, proxy_url)
        output = json.dumps(detail, indent=2, ensure_ascii=False) if args.format == "json" else format_text(detail)
        if args.output:
            Path(args.output).write_text(output + "\n", encoding="utf-8")
        else:
            print(output)
    except (
        exceptions.FailedToDownload, exceptions.AccessDenied, exceptions.InvalidStoryURL,
        exceptions.FailedToLogin, exceptions.AdultCheckRequired,
        exceptions.StoryDoesNotExist, exceptions.UnknownSite, exceptions.HTTPErrorFFF,
        requests.RequestException, OSError, ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())