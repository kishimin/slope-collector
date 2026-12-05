# ruff: noqa: INP001, T201
"""Fetch the published archive index and its monthly exports."""

import json
import os
import re
from pathlib import Path
from time import sleep
from urllib.parse import urlsplit

import httpx

EXPECTED_MEMBERS = 37
EXPECTED_MONTH_FILES = 2428
SERVER_ERROR_MIN = 500
RATE_LIMIT_STATUS = 429
INDEX_PATTERN = re.compile(
    r"name:\s*'([^']+)',\s*link:\s*'([a-z]+\.[a-z]+)',\s*ymList:\s*\[([^]]+)\]"
)
MONTH_PATTERN = re.compile(r"'(\d{4}(?:0[1-9]|1[0-2]))'")


def uncredentialed_https(url: str) -> str:
    """Validate an HTTPS URL before using it as an archive endpoint."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
        message = "archive endpoints must be credential-free HTTPS URLs"
        raise ValueError(message)
    return url.rstrip("/")


def fetch(client: httpx.Client, url: str) -> httpx.Response:
    """Pace requests and retry transient failures with bounded backoff."""
    for delay in (3, 6, 12):
        sleep(delay)
        try:
            response = client.get(url)
        except httpx.TransportError:
            continue
        if (
            response.status_code != RATE_LIMIT_STATUS
            and response.status_code < SERVER_ERROR_MIN
        ):
            return response.raise_for_status()
    message = "archive request exhausted its retry budget"
    raise RuntimeError(message)


def main() -> None:
    """Cache all referenced month files before the database step can run."""
    root = Path(os.environ["ARCHIVE_CACHE"])
    archive = uncredentialed_https(os.environ["ARCHIVE_BASE"])
    viewer = uncredentialed_https(os.environ["ARCHIVE_VIEW_BASE"])
    index_url = uncredentialed_https(os.environ["ARCHIVE_INDEX_URL"])
    root.mkdir(parents=True, exist_ok=True)
    if urlsplit(viewer).netloc == "" or urlsplit(archive).fragment:
        message = "invalid archive base URL"
        raise ValueError(message)
    with httpx.Client(timeout=30, follow_redirects=False) as client:
        index = fetch(client, index_url).text
        members = [
            {"name": name, "slug": slug, "months": MONTH_PATTERN.findall(raw_months)}
            for name, slug, raw_months in INDEX_PATTERN.findall(index)
        ]
        if (
            len(members) != EXPECTED_MEMBERS
            or sum(len(member["months"]) for member in members) != EXPECTED_MONTH_FILES
        ):
            message = "archive index no longer matches the approved scope"
            raise ValueError(message)
        (root / "index.json").write_text(json.dumps(members), encoding="utf-8")
        for member in members:
            slug = member["slug"]
            folder = root / slug
            folder.mkdir(exist_ok=True)
            for month in member["months"]:
                response = fetch(client, f"{archive}/{slug}/entries/{month}.json")
                items = response.json()
                if not isinstance(items, list) or not items:
                    message = "archive month did not return a nonempty list"
                    raise ValueError(message)
                (folder / f"{month}.json").write_text(response.text, encoding="utf-8")
            print(f"Downloaded {slug}: {len(member['months'])} months", flush=True)


if __name__ == "__main__":
    main()
