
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

Use --help to see the available story categories and sort options.
"""

import argparse
import csv
import json
import re
import sys
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


BASE_URL = "https://www.literotica.com"
SEARCH_URL = "https://search.literotica.com/"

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

SORT_BY_OPTIONS = ("favorite_count", "date_posted")


class LiteroticaSearcher:

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    def get_search_form(self):
        """Find the search form and its input fields."""

        response = self.session.get(
            SEARCH_URL, timeout=30
        )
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

        if sort_by == "date_posted":
            data["sort"] = "date"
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
            response = self.session.post(
                action, data=data, timeout=30
            )
        else:
            response = self.session.get(
                action, params=data, timeout=30
            )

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
            fieldnames=["id", "title", "url"],
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(results)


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
            "date-posted ordering"
        )
    )

    parser.add_argument(
        "-o", "--output",
        help="Optional CSV output filename"
    )

    args = parser.parse_args()

    try:
        searcher = LiteroticaSearcher()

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
        sys.exit(1)

    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

