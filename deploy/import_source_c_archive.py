# ruff: noqa: INP001, T201
"""Import a validated source C archive cache into the production database."""

from __future__ import annotations

import argparse
import json
import os
import re
import unicodedata
from datetime import UTC, datetime, timedelta, timezone
from hashlib import md5, sha256
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from app.config import SourceConfig, load_settings, load_source_config
from app.db.session import create_session_factory
from app.models.collection import Entity, Record, Source
from app.models.control import Target
from app.repositories.collection import SqlAlchemyCollectionRepository
from app.repositories.control import SqlAlchemyControlRepository
from app.scraping.adapter import MAX_BODY_BYTES, MAX_TITLE_CHARACTERS, SourceAdapter
from app.scraping.domain import CollectedAsset, CollectedRecord
from app.services.collection_gate import require_collection_allowed

HOST = urlsplit(os.environ["ARCHIVE_BASE"]).hostname
JST = timezone(timedelta(hours=9))
ROOT = Path(os.environ["ARCHIVE_CACHE"])


def identity(name: str) -> str:
    """Normalize names for matching the existing member."""
    return "".join(unicodedata.normalize("NFKC", name).split())


def normalize(  # noqa: PLR0913 - A member and its source contract identify the record.
    *,
    entry: dict[str, str | None],
    month: str,
    member: dict[str, str],
    key: str,
    source: SourceConfig,
    adapter: SourceAdapter,
) -> CollectedRecord:
    """Preserve source identity and sanitize archived article HTML."""
    archive_id = entry.get("id")
    if archive_id and (
        not re.fullmatch(r"[0-9]{12}", archive_id) or not archive_id.startswith(month)
    ):
        message = "archive article identity mismatch"
        raise ValueError(message)
    date = datetime.strptime(str(entry["date"]), "%Y%m%d").replace(tzinfo=JST)
    if date.strftime("%Y%m") != month:
        message = "archive month mismatch"
        raise ValueError(message)
    if archive_id:
        article_id = str(int(archive_id[-6:]))
        source_path = source.detail_path.format(record_id=article_id)
    else:
        locator = (str(entry["date"]) + str(entry["title"])).encode()
        page_key = md5(locator, usedforsecurity=False).hexdigest()
        article_id = (
            "archive:" + sha256(locator + (entry["body"] or "").encode()).hexdigest()
        )
        source_path = (
            f"{os.environ['ARCHIVE_VIEW_BASE']}/{member['slug']}/{month}/{page_key}"
        )
    title = unicodedata.normalize("NFC", str(entry["title"])).strip()
    if len(title) > MAX_TITLE_CHARACTERS:
        message = "archive title is invalid"
        raise ValueError(message)
    fragment = BeautifulSoup("<div>" + (entry["body"] or "") + "</div>", "html.parser")
    container = fragment.div
    approved_images = {}
    for img in container.select("img"):
        url = img.get("src", "")
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != HOST
            or not parsed.path.startswith("/" + member["slug"] + "/")
        ):
            img.decompose()
        else:
            approved_images.setdefault(parsed.path, url)
    sanitized = adapter._sanitize_body(container)  # noqa: SLF001
    safe = BeautifulSoup(sanitized, "html.parser")
    assets = []
    for img in safe.select("img[src]"):
        url = approved_images.get(urlsplit(img["src"]).path)
        if url is None:
            img.decompose()
            continue
        img["src"] = url
        assets.append(CollectedAsset(url, len(assets), img.get("alt")))
    body = safe.decode_contents()
    if len(body.encode()) > MAX_BODY_BYTES:
        message = "archive body exceeds limit"
        raise ValueError(message)
    return CollectedRecord(
        source_key="source_c",
        entity_external_key=key,
        external_key=article_id,
        private_name=member["name"],
        title=title,
        body_html=body,
        source_path=source_path,
        published_at=date.astimezone(UTC),
        assets=tuple(assets),
        source_name=source.name,
    )


def main() -> int:  # noqa: C901, PLR0912, PLR0915 - Keep validation and import progress in one place.
    """Validate the archive cache and optionally apply it."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    source = load_source_config(settings, "source_c")
    adapter = SourceAdapter(
        "source_c",
        source.model_copy(
            update={"allowed_cdn_hosts": (*source.allowed_cdn_hosts, HOST)}
        ),
    )
    members = json.loads((ROOT / "index.json").read_text(encoding="utf-8-sig"))
    if args.apply and any(
        not (ROOT / member["slug"] / (month + ".json")).is_file()
        for member in members
        for month in member["months"]
    ):
        message = "archive cache is incomplete"
        raise ValueError(message)
    sessions = create_session_factory(settings) if args.apply else None
    if sessions is not None and settings.environment != "production":
        message = "expected production settings"
        raise ValueError(message)
    if sessions is not None:
        try:
            with sessions() as db:
                db.execute(text("SELECT 1"))
        except OperationalError as exc:
            code = exc.orig.args[0] if exc.orig and exc.orig.args else "unknown"
            print(
                f"Production MariaDB connection failed (error {code}). "
                "No articles were written."
            )
            return 1
    completed = total = saved = skipped = failures = 0
    for member in members:
        paths = [
            (month, ROOT / member["slug"] / (month + ".json"))
            for month in member["months"]
        ]
        present = [(month, p) for month, p in paths if p.exists()]
        if args.apply and len(present) != len(paths):
            print(
                member["slug"],
                "pending_month_files",
                len(paths) - len(present),
                flush=True,
            )
            continue
        if len(present) == len(paths):
            completed += 1
        record_member = member
        name_key = identity(member["name"])
        key = "archive:" + member["slug"]
        existing_paths = set()
        existing_dates = set()
        if sessions is not None:
            with sessions() as db:
                entities = db.scalars(
                    select(Entity).join(Source).where(Source.name == source.name)
                ).all()
                matched = [item for item in entities if identity(item.name) == name_key]
                if len(matched) > 1 or (matched and matched[0].is_active):
                    print(member["slug"], "ambiguous_or_active_member")
                    failures += 1
                    continue
                if matched:
                    key = matched[0].external_key
                    stored = db.execute(
                        select(
                            Record.source_url, Record.title, Record.published_at
                        ).where(Record.entity_id == matched[0].id)
                    ).all()
                    existing_paths = {row.source_url for row in stored}
                    existing_dates = {
                        (
                            identity(row.title),
                            row.published_at.replace(tzinfo=UTC).astimezone(JST).date(),
                        )
                        for row in stored
                    }
                    record_member = dict(member, name=matched[0].name)
            controls = SqlAlchemyControlRepository(sessions)
            repository = SqlAlchemyCollectionRepository(sessions)
            require_collection_allowed(controls, Target("source_c", "archive"), set())
        seen = set()
        for month, path in present:
            items = json.loads(path.read_text(encoding="utf-8-sig"))
            for entry in items:
                try:
                    record = normalize(
                        entry=entry,
                        month=month,
                        member=record_member,
                        key=key,
                        source=source,
                        adapter=adapter,
                    )
                    if record.external_key in seen:
                        failures += 1
                        print(member["slug"], month, "duplicate archive article ID")
                        continue
                    seen.add(record.external_key)
                    total += 1
                    if sessions is not None:
                        require_collection_allowed(
                            controls, Target("source_c", "archive"), set()
                        )
                        if (
                            record.source_path in existing_paths
                            or (
                                not entry.get("id")
                                and (
                                    identity(record.title),
                                    record.published_at.astimezone(JST).date(),
                                )
                                in existing_dates
                            )
                            or repository.existing_record_keys(
                                source.name, key, (record.external_key,)
                            )
                        ):
                            skipped += 1
                        elif repository.persist_archive(record):
                            saved += 1
                        else:
                            skipped += 1
                except ValueError as exc:
                    failures += 1
                    print(member["slug"], month, entry.get("id"), type(exc).__name__)
        if present:
            print(
                member["slug"],
                "reviewed",
                len(seen),
                "files",
                len(present),
                "/",
                len(paths),
                flush=True,
            )
    print(
        "complete_members",
        completed,
        "reviewed",
        total,
        "saved",
        saved,
        "skipped",
        skipped,
        "errors",
        failures,
    )
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
