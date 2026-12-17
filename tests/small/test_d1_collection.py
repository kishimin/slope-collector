"""Regression tests for the D1 daily collector storage boundary."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch

import httpx
import pytest

from app.models.control import ControlStorageError, Target
from app.repositories.d1 import D1CollectionRepository, D1StorageError
from app.scraping.domain import CollectedAsset, CollectedRecord

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.small


@pytest.fixture
def repository() -> Iterator[tuple[D1CollectionRepository, sqlite3.Connection]]:
    """Execute API batches with SQLite transaction semantics."""
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.row_factory = sqlite3.Row
        connection.executescript("""
            CREATE TABLE sources (id INTEGER PRIMARY KEY, name TEXT UNIQUE);
            CREATE TABLE entities (id INTEGER PRIMARY KEY, source_id INTEGER,
                external_key TEXT, name TEXT, is_active INTEGER, updated_at TEXT,
                UNIQUE(source_id, external_key));
            CREATE TABLE records (id INTEGER PRIMARY KEY, entity_id INTEGER,
                external_key TEXT,
                title TEXT, body TEXT, source_url TEXT, published_at TEXT,
                UNIQUE(entity_id, external_key));
            CREATE TABLE assets (id INTEGER PRIMARY KEY, record_id INTEGER,
                source_url TEXT,
                position INTEGER CHECK(position >= 0), alt_text TEXT,
                UNIQUE(record_id, position));
            INSERT INTO sources VALUES (1, 'group');
        """)
        connection.executescript(
            Path("d1/migrations/0001_record_totals.sql").read_text(encoding="utf-8")
        )

        connection.executescript(
            Path("d1/migrations/0002_collection_controls.sql").read_text(
                encoding="utf-8"
            )
        )

        def handle(request: httpx.Request) -> httpx.Response:
            assert request.headers["authorization"] == "Bearer test-token"
            body = json.loads(request.content)
            try:
                with connection:
                    results = [
                        {
                            "success": True,
                            "results": [
                                dict(row)
                                for row in connection.execute(
                                    item["sql"], item["params"]
                                )
                            ],
                        }
                        for item in body["batch"]
                    ]
            except sqlite3.IntegrityError:
                return httpx.Response(400, json={"success": False})
            return httpx.Response(200, json={"success": True, "result": results})

        with (
            httpx.Client(transport=httpx.MockTransport(handle)) as client,
            patch.dict(
                "os.environ",
                {
                    "D1_ACCOUNT_ID": "a" * 32,
                    "D1_DATABASE_ID": "11111111-1111-1111-1111-111111111111",
                    "D1_API_TOKEN": "test-token",
                },
            ),
        ):
            yield D1CollectionRepository(client), connection


def article(position: int = 0) -> CollectedRecord:
    """Provide one article and its asset."""
    return CollectedRecord(
        source_key="source_a",
        source_name="group",
        entity_external_key="author",
        external_key="post",
        private_name="Author",
        title="Post",
        body_html="Article body",
        source_path="/posts/post",
        published_at=datetime(2026, 12, 17, tzinfo=UTC),
        assets=(CollectedAsset("/image", position, None),),
    )


def test_daily_write_is_idempotent_and_updates_totals(
    repository: tuple[D1CollectionRepository, sqlite3.Connection],
) -> None:
    """A retry preserves one article, one asset, and the exact total."""
    store, db = repository
    assert store.is_entity_active("group", "author")
    assert store.persist(article())
    assert not store.persist(article())
    assert store.existing_record_keys("group", "author", ("post", "missing")) == {
        "post"
    }
    assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 1
    assert (
        db.execute("SELECT total FROM record_totals WHERE entity_id=0").fetchone()[0]
        == 1
    )


def test_failed_asset_write_leaves_no_article(
    repository: tuple[D1CollectionRepository, sqlite3.Connection],
) -> None:
    """Roll back the article and aggregate when asset insertion fails."""
    store, db = repository
    with pytest.raises(RuntimeError, match="D1"):
        store.persist(article(-1))
    assert db.execute("SELECT count(*) FROM records").fetchone()[0] == 0
    assert (
        db.execute("SELECT total FROM record_totals WHERE entity_id=0").fetchone()[0]
        == 0
    )


def test_daily_collection_requires_explicit_pause_states(
    repository: tuple[D1CollectionRepository, sqlite3.Connection],
) -> None:
    """Refuse to scrape before maintenance state has been transferred."""
    store, db = repository
    target = Target("source_a", "official")
    with pytest.raises(D1StorageError, match="missing maintenance state"):
        store.verify_checkpoints()
    with pytest.raises(ControlStorageError):
        store.get(target)
    db.executemany(
        "INSERT INTO collection_controls VALUES (?, ?)",
        (("source_a:official", 1), ("source_b:official", 0), ("source_c:official", 0)),
    )
    store.verify_checkpoints()
    assert store.get(target).paused
    assert not store.get(Target("source_b", "official")).paused
