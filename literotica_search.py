
#!/usr/bin/env python3
"""
Search Literotica stories by keyword, category, page and sort order.

Usage:
    python literotica_search.py --keyword "romance"
    python literotica_search.py --keyword "romance" --category "Romance"
    python literotica_search.py --keyword "love story" --page 3
    python literotica_search.py --keyword "romance" --page 2 --output results.csv
    python literotica_search.py --keyword "romance" --sort-by favorite_count
    python literotica_search.py --keyword "romance" --sort-by date_posted
    python literotica_search.py --keyword "romance" --sort-by vote_score
    python literotica_search.py --keyword "romance" --cookies cookies.txt --user-agent "browser user agent"
    python literotica_search.py --keyword "romance" --use-flaresolverr-proxy

Use --help to see the available story categories and sort options.
CSV output includes id, title, url and favourite_count columns.
If the site challenges requests, export cookies in Netscape/Mozilla format
from an authorized browser session and use its matching user agent. Cookies
can expire or be rejected, and may be bound to the browser or IP address.
FlareSolverr mode requires a running FlareSolverr service and uses its browser
session instead of --cookies or --user-agent.
FlareSolverr defaults are read from ./personal.ini using FanFicFare settings.
Command-line options override these defaults; use --no-use-flaresolverr-proxy
to disable FlareSolverr when it is enabled in the file.
Cookies are stored in .cookies in the current directory and reused on later
requests and runs. Treat this file as sensitive; cookies can expire.
"""

import argparse
import configparser
from contextlib import contextmanager
import csv
import http.cookiejar
import json
import logging
import re
import sys
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from persistent_cookies import load_cookies, save_cookies


BASE_URL = "https://www.literotica.com"
SEARCH_URL = "https://search.literotica.com/"
FLARESOLVERR_URL = "http://127.0.0.1:8191/v1"
COOKIE_PATH = Path(".cookies")
PERSONAL_INI_PATH = Path("personal.ini")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

CATEGORY_IDS = {
    "Anal": 37,
    "Audio": 39,
    "BDSM": 31,
    "Chain Stories": 28,
    "Crossdressing": 58,
    "Erotic Couplings": 2,
    "Erotic Horror": 51,
    "Exhibitionist & Voyeur": 4,
    "Fan Fiction & Celebrities": 27,
    "Fetish": 5,
    "First Time": 40,
    "Gay Male": 6,
    "Group Sex": 7,
    "How To": 8,
    "Humor & Satire": 34,
    "Illustrated": 45,
    "Interracial Love": 10,
    "Lesbian Sex": 11,
    "Letters & Transcripts": 53,
    "Loving Wives": 12,
    "Mature": 26,
    "Mind Control": 29,
    "Non-English": 32,
    "Non-Erotic": 35,
    "NonHuman": 14,
    "Novels and Novellas": 33,
    "Reluctance/NonConsent": 13,
    "Reviews & Essays": 3,
    "Romance": 15,
    "Sci-Fi & Fantasy": 38,
    "Taboo/Incest": 9,
    "Toys & Masturbation": 16,
    "Transgender": 48,
    # Previously supported names for categories renamed by the site.
    "Adult Humor": 34,
    "Incest/Taboo": 9,
    "Lesbian": 11,
    "Masturbation": 16,
    "NonConsent/Reluctance": 13,
    "Novels": 33,
}

SORT_BY_OPTIONS = ("favorite_count", "date_posted", "vote_score")


def read_proxy_settings(path):
    try:
        config_file = path.open(encoding="utf-8-sig")
    except FileNotFoundError:
        return None

    from fanficfare.configurable import Configuration

    logging.getLogger("fanficfare").setLevel(logging.WARNING)
    configuration = Configuration(["literotica.com"], "epub")
    with config_file:
        configuration.read_file(config_file)
    return {
        "enabled": configuration.getConfig("use_flaresolverr_proxy", False),
        "protocol": configuration.getConfig("flaresolverr_proxy_protocol", "http"),
        "address": configuration.getConfig("flaresolverr_proxy_address", "localhost"),
        "port": configuration.getConfig("flaresolverr_proxy_port", "8191"),
    }


def proxy_enabled(value):
    if value is False or value == "":
        return False
    if isinstance(value, str) and value.lower() in ("true", "withimages", "directimages"):
        return True
    raise ValueError("Invalid use_flaresolverr_proxy in personal.ini.")


def validate_proxy_url(url, from_ini=False):
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid FlareSolverr URL port.") from exc
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or port == 0
            or any(char.isspace() for char in parsed.hostname)
            or (from_ini and (parsed.path != "/v1" or port is None))):
        raise ValueError("FlareSolverr URL must be an HTTP(S) URL without credentials or query.")
    return url


def cookies_for_url(jar, url):
    prepared = requests.Request("GET", url).prepare()
    matches = []
    for cookie in jar:
        if not cookie.domain:
            continue
        single = http.cookiejar.CookieJar(
            policy=http.cookiejar.DefaultCookiePolicy(
                strict_ns_domain=http.cookiejar.DefaultCookiePolicy.DomainStrictNonDomain
            )
        )
        single.set_cookie(cookie)
        if requests.cookies.get_cookie_header(single, prepared):
            matches.append(cookie)
    return matches


def solver_cookies(jar, url, values):
    if not isinstance(values, list):
        raise RuntimeError("FlareSolverr returned invalid cookies.")
    host = urlparse(url).hostname
    if not host:
        raise RuntimeError("FlareSolverr returned an invalid solution URL.")
    cookies = []
    for value in values:
        if not isinstance(value, dict):
            raise RuntimeError("FlareSolverr returned an invalid cookie.")
        name, content = value.get("name"), value.get("value")
        domain, path = value.get("domain"), value.get("path")
        expires = value.get("expires", value.get("expiry"))
        if (
            not isinstance(name, str) or not name
            or not isinstance(content, str)
            or not isinstance(domain, str) or not domain
            or not isinstance(path, str) or not path.startswith("/")
            or not (host == domain.lstrip(".").lower()
                    or host.endswith("." + domain.lstrip(".").lower()))
            or (expires is not None and
                (not isinstance(expires, (int, float)) or isinstance(expires, bool)))
            or not isinstance(value.get("secure", False), bool)
            or not isinstance(value.get("httpOnly", False), bool)
        ):
            raise RuntimeError("FlareSolverr returned an invalid cookie.")
        if expires == -1:
            expires = None
        elif expires is not None:
            expires = int(expires)
        domain_cookie = domain.startswith(".")
        cookies.append(http.cookiejar.Cookie(
            version=0, name=name, value=content, port=None, port_specified=False,
            domain=domain, domain_specified=domain_cookie, domain_initial_dot=domain_cookie,
            path=path, path_specified=True, secure=value.get("secure", False),
            expires=expires, discard=expires is None, comment=None, comment_url=None,
            rest={http.cookiejar.HTTPONLY_ATTR: None} if value.get("httpOnly", False) else {},
        ))
    for cookie in cookies_for_url(jar, url):
        jar.clear(cookie.domain, cookie.path, cookie.name)
    for cookie in cookies:
        jar.set_cookie(cookie)


class LiteroticaSearcher:

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self.session.cookies = http.cookiejar.MozillaCookieJar()
        self.session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(
            strict_ns_domain=http.cookiejar.DefaultCookiePolicy.DomainStrictNonDomain
        ))
        load_cookies(self.session.cookies, COOKIE_PATH)
        self.session.hooks["response"].append(self.save_response_cookies)
        self.solver_session = requests.Session()
        self.flaresolverr_url = None
        self.flaresolverr_session = None

    def save_response_cookies(self, response, *args, **kwargs):
        requests.cookies.extract_cookies_to_jar(
            self.session.cookies, response.request, response.raw
        )
        save_cookies(self.session.cookies, COOKIE_PATH)

    def flaresolverr_command(self, payload):
        response = self.solver_session.post(
            self.flaresolverr_url, json=payload, timeout=70
        )
        try:
            result = response.json()
        except requests.exceptions.JSONDecodeError as exc:
            response.raise_for_status()
            raise RuntimeError("FlareSolverr returned invalid JSON.") from exc
        if not isinstance(result, dict):
            response.raise_for_status()
            raise RuntimeError("FlareSolverr returned an invalid response.")
        if result.get("status") != "ok":
            raise RuntimeError(
                f"FlareSolverr request failed: {result.get('message', 'unknown error')}"
            )
        response.raise_for_status()
        return result

    @contextmanager
    def search_session(self):
        if not self.flaresolverr_url:
            yield
            return

        result = self.flaresolverr_command({"cmd": "sessions.create"})
        session_id = result.get("session")
        if not isinstance(session_id, str) or not session_id:
            raise RuntimeError("FlareSolverr did not return a session ID.")
        self.flaresolverr_session = session_id
        try:
            yield
        finally:
            self.flaresolverr_session = None
            try:
                self.flaresolverr_command(
                    {"cmd": "sessions.destroy", "session": session_id}
                )
            except (requests.RequestException, RuntimeError) as exc:
                print(f"FlareSolverr session cleanup failed: {exc}", file=sys.stderr)

    def request(self, method, url, params=None, data=None):
        if not self.flaresolverr_url:
            if method == "GET":
                if params is None:
                    return self.session.get(url, timeout=30)
                return self.session.get(url, params=params, timeout=30)
            return self.session.post(url, data=data, timeout=30)

        prepared = requests.Request(method, url, params=params, data=data).prepare()
        payload = {
            "cmd": f"request.{method.lower()}",
            "url": prepared.url,
            "maxTimeout": 59000,
            "cookies": [
                {
                    "name": cookie.name, "value": cookie.value,
                    "domain": cookie.domain, "path": cookie.path,
                    "secure": cookie.secure,
                    "httpOnly": (
                        cookie.has_nonstandard_attr("HttpOnly")
                        or cookie.has_nonstandard_attr(http.cookiejar.HTTPONLY_ATTR)
                    ),
                    **({"expires": cookie.expires} if cookie.expires is not None else {}),
                }
                for cookie in cookies_for_url(self.session.cookies, prepared.url)
            ],
        }
        if self.flaresolverr_session:
            payload["session"] = self.flaresolverr_session
        if method == "POST":
            payload["postData"] = urlencode(data or {})
        result = self.flaresolverr_command(payload)
        solution = result.get("solution")
        if (
            not isinstance(solution, dict)
            or not isinstance(solution.get("status"), int)
            or isinstance(solution.get("status"), bool)
            or not isinstance(solution.get("url"), str)
            or not isinstance(solution.get("response"), str)
        ):
            raise RuntimeError("FlareSolverr returned an invalid solution.")
        solver_cookies(self.session.cookies, solution["url"], solution.get("cookies"))
        save_cookies(self.session.cookies, COOKIE_PATH)
        response = requests.Response()
        response.status_code = solution["status"]
        response.url = solution["url"]
        response.encoding = "utf-8"
        response._content = solution["response"].encode("utf-8")
        return response

    def get_search_form(self):
        """Find the search form and its input fields."""

        response = self.request("GET", SEARCH_URL)
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        forms = soup.find_all("form")

        for form in forms:
            inputs = form.find_all(
                ["input", "select", "textarea"]
            )

            searchable = any(
                any(
                    word in " ".join([
                        element.get("name", ""),
                        element.get("placeholder", ""),
                        element.get("id", ""),
                    ]).lower()
                    for word in ("search", "query", "keyword")
                )
                for element in inputs
            )

            if searchable:
                return response.url, form

        raise RuntimeError(
            "Cannot locate the search form. "
            "The website may have changed its HTML "
            "or may require JavaScript."
        )

    @staticmethod
    def find_keyword_field(form):
        """Identify the keyword input."""

        for element in form.find_all(
            ["input", "textarea"]
        ):
            name = element.get("name", "").lower()
            placeholder = element.get(
                "placeholder", ""
            ).lower()

            if (
                element.name == "textarea"
                or any(
                    x in name + " " + placeholder
                    for x in ("search", "query", "keyword")
                )
            ):
                return element.get("name")

        raise RuntimeError("Keyword field not found.")

    def build_form_data(self, form, keyword, category, page, sort_by=None):
        """Collect default form values and apply search criteria."""

        data = {}

        for element in form.find_all(
            ["input", "select", "textarea"]
        ):
            name = element.get("name")

            if not name:
                continue

            if element.name == "input":
                input_type = element.get("type", "text")

                if input_type in ("submit", "button", "file"):
                    continue

                if input_type in ("checkbox", "radio"):
                    if element.has_attr("checked"):
                        data[name] = element.get("value", "on")
                    continue

                data[name] = element.get("value", "")

            elif element.name == "textarea":
                data[name] = element.get_text()

            elif element.name == "select":
                selected = element.find(
                    "option", selected=True
                )
                if selected:
                    data[name] = selected.get("value", "")
                else:
                    first = element.find("option")
                    if first:
                        data[name] = first.get("value", "")

        keyword_field = self.find_keyword_field(form)
        data[keyword_field] = keyword

        if category:
            matches = [
                category_id
                for name, category_id in CATEGORY_IDS.items()
                if name.lower() == category.lower()
            ]
            if not matches:
                raise ValueError(f"Unknown story category: {category}")
            data["categories"] = str(matches[0])

        if sort_by in ("date_posted", "vote_score"):
            data["sort"] = "date" if sort_by == "date_posted" else "vote"
            data["sortOrder"] = "desc"

        # Common pagination field names.
        page_fields = (
            "page", "p", "page_num", "pageNumber"
        )

        for field in page_fields:
            if field in data:
                data[field] = str(page)
                break
        else:
            # Add page parameter if no pagination field exists.
            data["page"] = str(page)

        return data

    @staticmethod
    def extract_results(html):
        """Extract story IDs, titles and favorite counts from search results."""

        soup = BeautifulSoup(html, "html.parser")
        results = []
        seen = set()

        for link in soup.find_all("a", href=True):

            href = urljoin(BASE_URL, link["href"])
            parsed = urlparse(href)

            match = re.search(
                r"/s/([^/?#]+)",
                parsed.path
            )

            if not match:
                continue

            story_id = match.group(1)
            title = link.get_text(" ", strip=True)

            if not title or story_id in seen:
                continue

            seen.add(story_id)

            results.append({
                "id": story_id,
                "title": title,
                "url": href,
            })

        if not results:
            return results

        state_match = re.search(
            r"\bstate='((?:\\.|[^'\\])*)'", html
        )
        if not state_match:
            raise RuntimeError("Search result metadata is missing.")

        state_json = re.sub(
            r"\\(['\\])", lambda match: match.group(1),
            state_match.group(1)
        )
        try:
            state = json.loads(state_json)
            stories = state["search"]["list"]
            favorites = {
                story["url"]: story["favorite_count"]
                for story in stories
            }
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise RuntimeError("Invalid search result metadata.") from exc

        for story in results:
            count = favorites.get(story["id"])
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise RuntimeError(
                    f"Favorite count missing or invalid for story {story['id']}."
                )
            story["favorite_count"] = count

        return results

    def search(self, keyword, category=None, page=1, sort_by=None):
        """Execute the search and return matching stories."""

        if page < 1:
            raise ValueError("Page must be >= 1")
        if sort_by is not None and sort_by not in SORT_BY_OPTIONS:
            raise ValueError(f"Unknown sort option: {sort_by}")

        with self.search_session():
            return self._search(keyword, category, page, sort_by)

    def _search(self, keyword, category, page, sort_by):
        form_url, form = self.get_search_form()

        data = self.build_form_data(
            form, keyword, category, page, sort_by
        )

        action = urljoin(
            form_url,
            form.get("action") or form_url
        )

        method = form.get("method", "get").lower()

        print(f"Search keyword: {keyword}")
        print(f"Category: {category or 'All'}")
        print(f"Page: {page}")
        if sort_by:
            print(f"Sort by: {sort_by.replace('_', ' ')}")
        print(f"Search URL: {action}")

        if method == "post":
            response = self.request("POST", action, data=data)
        else:
            response = self.request("GET", action, params=data)

        response.raise_for_status()

        results = self.extract_results(response.text)
        if sort_by == "favorite_count":
            results = sorted(
                results,
                key=lambda story: story["favorite_count"],
                reverse=True,
            )
        return results


def save_csv(results, filename):
    with open(
        filename, "w", newline="", encoding="utf-8-sig"
    ) as file:
        writer = csv.DictWriter(
            file,
            fieldnames=["id", "title", "url", "favourite_count"],
            extrasaction="ignore",
        )
        writer.writeheader()
        for story in results:
            writer.writerow({**story, "favourite_count": story["favorite_count"]})


def main():
    parser = argparse.ArgumentParser(
        description="Search Literotica stories"
    )

    parser.add_argument(
        "-k", "--keyword",
        required=True,
        help="Search keyword or phrase"
    )

    parser.add_argument(
        "-c", "--category",
        choices=CATEGORY_IDS,
        help="Story category"
    )

    parser.add_argument(
        "-p", "--page",
        type=int,
        default=1,
        help="Page number (default: 1)"
    )

    parser.add_argument(
        "--sort-by",
        choices=SORT_BY_OPTIONS,
        help=(
            "Sort returned results by favorite count, or use the site's "
            "date-posted or vote-score ordering"
        )
    )

    parser.add_argument(
        "-o", "--output",
        help="Optional CSV output filename (includes favourite_count)"
    )

    parser.add_argument(
        "--cookies", "--mozilla-cookies",
        help="Netscape-format cookies.txt exported from an authorized session",
    )
    parser.add_argument(
        "--user-agent",
        help="User agent from the session that exported the cookies",
    )
    proxy_group = parser.add_mutually_exclusive_group()
    proxy_group.add_argument(
        "--use-flaresolverr-proxy", "--use_flaresolverr_proxy",
        action="store_true", default=None,
        help="Send searches through a running FlareSolverr service",
    )
    proxy_group.add_argument(
        "--no-use-flaresolverr-proxy", dest="use_flaresolverr_proxy",
        action="store_false",
        help="Disable FlareSolverr even if personal.ini enables it",
    )
    parser.add_argument(
        "--flaresolverr-url",
        help=f"FlareSolverr API URL (default: personal.ini or {FLARESOLVERR_URL})",
    )

    args = parser.parse_args()
    try:
        settings = read_proxy_settings(PERSONAL_INI_PATH)
        enabled = (
            args.use_flaresolverr_proxy
            if args.use_flaresolverr_proxy is not None
            else proxy_enabled(settings["enabled"]) if settings else False
        )
        proxy_url = None
        if enabled:
            if args.flaresolverr_url:
                proxy_url = args.flaresolverr_url
            elif settings:
                proxy_url = (
                    f"{settings['protocol']}://{settings['address']}:{settings['port']}/v1"
                )
            else:
                proxy_url = FLARESOLVERR_URL
            validate_proxy_url(proxy_url, from_ini=bool(settings and not args.flaresolverr_url))
    except (OSError, configparser.Error, ValueError) as exc:
        parser.error(f"Invalid FlareSolverr configuration: {exc}")

    if enabled and (args.cookies or args.user_agent):
        parser.error("FlareSolverr cannot be combined with --cookies or --user-agent; "
                     "use --no-use-flaresolverr-proxy to disable it")
    if args.flaresolverr_url and not enabled:
        parser.error("--flaresolverr-url requires --use-flaresolverr-proxy")

    try:
        searcher = LiteroticaSearcher()
        if enabled:
            searcher.flaresolverr_url = proxy_url
        if args.cookies:
            jar = http.cookiejar.MozillaCookieJar(args.cookies)
            try:
                jar.load(ignore_discard=True)
            except (OSError, http.cookiejar.LoadError) as exc:
                parser.error(f"Cannot load cookies file: {exc}")
            for cookie in jar:
                searcher.session.cookies.set_cookie(cookie)
        if args.user_agent:
            searcher.session.headers["User-Agent"] = args.user_agent

        results = searcher.search(
            keyword=args.keyword,
            category=args.category,
            page=args.page,
            sort_by=args.sort_by,
        )

        print(f"\nFound {len(results)} stories:\n")

        for story in results:
            print(
                f"{story['title']} | {story['id']} | "
                f"({story['favorite_count']})"
            )

        if args.output:
            save_csv(results, args.output)
            print(f"\nSaved to {args.output}")

    except requests.RequestException as exc:
        print(f"HTTP error: {exc}", file=sys.stderr)
        if exc.response is not None and exc.response.status_code == 403:
            print(
                "The site rejected the request. If you have an authorized "
                "browser session, try fresh cookies.txt and its matching "
                "user agent; the site may still reject them.",
                file=sys.stderr,
            )
        sys.exit(1)

    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

