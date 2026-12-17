"""Cloudflare D1 persistence for the daily collector."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC
from typing import TYPE_CHECKING, Any

import httpx

from app.models.control import ControlState, ControlStorageError

if TYPE_CHECKING:
    from app.models.control import Target
    from app.scraping.domain import CollectedRecord

type Parameter = str | int
type Statement = tuple[str, tuple[Parameter, ...]]

OFFICIAL_TARGETS = ("source_a:official", "source_b:official", "source_c:official")

ENTITY_QUERY = """
    SELECT e.id FROM entities e JOIN sources s ON s.id=e.source_id
    WHERE s.name = ? AND e.external_key = ?
"""


class D1StorageError(RuntimeError):
    """Report a storage failure without exposing data or credentials."""


class D1CollectionRepository:
    """Store daily checkpoints and article assets in the same D1 database."""

    def __init__(self, client: httpx.Client) -> None:
        """Bind a client and validate the private D1 configuration."""
        self._client = client
        account = os.environ.get("D1_ACCOUNT_ID", "")
        database = os.environ.get("D1_DATABASE_ID", "")
        self._token = os.environ.get("D1_API_TOKEN", "")
        if (
            not re.fullmatch(r"[0-9a-f]{32}", account)
            or not re.fullmatch(
                r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", database
            )
            or not self._token
        ):
            message = "D1 account, database, and API token must be configured"
            raise D1StorageError(message)
        self._url = (
            f"https://api.cloudflare.com/client/v4/accounts/{account}"
            f"/d1/database/{database}/query"
        )

    def _batch(self, *statements: Statement) -> list[list[dict[str, Any]]]:
        try:
            response = self._client.post(
                self._url,
                headers={"Authorization": f"Bearer {self._token}"},
                json={
                    "batch": [
                        {"sql": sql, "params": [str(value) for value in params]}
                        for sql, params in statements
                    ]
                },
            )
            response.raise_for_status()
            payload = response.json()
            results = payload.get("result")
            if (
                payload.get("success") is True
                and isinstance(results, list)
                and len(results) == len(statements)
                and all(result.get("success") is True for result in results)
            ):
                return [result["results"] for result in results]
        except httpx.HTTPError, ValueError, AttributeError, KeyError, TypeError:
            pass
        message = "D1 collection storage request failed"
        raise D1StorageError(message)

    def verify_checkpoints(self) -> None:
        """Require migrated identities and an explicit pause state before scraping."""
        legacy, controls = self._batch(
            (
                "SELECT 1 FROM entities WHERE external_key LIKE 'legacy:%' LIMIT 1",
                (),
            ),
            (
                "SELECT target FROM collection_controls WHERE target IN (?, ?, ?)",
                OFFICIAL_TARGETS,
            ),
        )
        if legacy or len(controls) != len(OFFICIAL_TARGETS):
            message = "D1 has unresolved legacy identities or missing maintenance state"
            raise D1StorageError(message)

    def get(self, target: Target) -> ControlState:
        """Fail closed when the operator's maintenance state cannot be read."""
        try:
            (rows,) = self._batch(
                (
                    "SELECT paused FROM collection_controls WHERE target = ?",
                    (target.key,),
                )
            )
        except D1StorageError as error:
            raise ControlStorageError from error
        if not rows:
            raise ControlStorageError
        return ControlState(
            source=target.source, site=target.site, paused=bool(rows[0]["paused"])
        )

    def is_entity_active(self, source_name: str, entity_external_key: str) -> bool:
        """Exclude members explicitly marked inactive."""
        (rows,) = self._batch(
            (
                """
                SELECT e.is_active FROM entities e JOIN sources s ON s.id=e.source_id
                WHERE s.name = ? AND e.external_key = ?
                """,
                (source_name, entity_external_key),
            )
        )
        return not rows or bool(rows[0]["is_active"])

    def existing_record_keys(
        self,
        source_name: str,
        entity_external_key: str,
        record_external_keys: tuple[str, ...],
    ) -> frozenset[str]:
        """Return saved keys from one discovered page."""
        if not record_external_keys:
            return frozenset()
        (rows,) = self._batch(
            (
                f"""
                SELECT external_key FROM records
                WHERE entity_id = ({ENTITY_QUERY})
                  AND external_key IN (SELECT value FROM json_each(?))
                """,  # noqa: S608 - Only a fixed query fragment is interpolated.
                (source_name, entity_external_key, json.dumps(record_external_keys)),
            )
        )
        return frozenset(row["external_key"] for row in rows)

    def persist(self, record: CollectedRecord) -> bool:
        """Insert new records and assets atomically, leaving prior records intact."""
        source = record.source_name or record.source_key
        identity = (source, record.entity_external_key)
        published = record.published_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
        assets = json.dumps(
            [
                {
                    "path": asset.source_path,
                    "position": asset.position,
                    "alt": asset.alt_text,
                }
                for asset in record.assets
            ]
        )
        _, _, _, created, _ = self._batch(
            (
                """
                UPDATE sources SET name = ? WHERE name = ?
                  AND NOT EXISTS (SELECT 1 FROM sources WHERE name = ?)
                """,
                (source, record.source_key, source),
            ),
            (
                "INSERT INTO sources(name) VALUES (?) ON CONFLICT(name) DO NOTHING",
                (source,),
            ),
            (
                """
                INSERT INTO entities (source_id, external_key, name, is_active)
                VALUES ((SELECT id FROM sources WHERE name = ?), ?, ?, 1)
                ON CONFLICT (source_id, external_key) DO UPDATE
                SET name = excluded.name, updated_at = CURRENT_TIMESTAMP
                WHERE entities.name <> excluded.name
                """,
                (*identity, record.private_name),
            ),
            (
                f"""
                INSERT INTO records
                    (entity_id, external_key, title, body, source_url, published_at)
                SELECT ({ENTITY_QUERY}), ?, ?, ?, ?, ?
                WHERE (SELECT is_active FROM entities WHERE id = ({ENTITY_QUERY})) = 1
                ON CONFLICT (entity_id, external_key) DO NOTHING
                RETURNING id
                """,  # noqa: S608 - Only a fixed query fragment is interpolated.
                (
                    *identity,
                    record.external_key,
                    record.title,
                    record.body_html,
                    record.source_path,
                    published,
                    *identity,
                ),
            ),
            (
                f"""
                INSERT INTO assets (record_id, source_url, position, alt_text)
                SELECT (SELECT id FROM records WHERE entity_id = ({ENTITY_QUERY})
                        AND external_key = ?),
                       value->>'path', value->>'position', value->>'alt'
                FROM json_each(?) WHERE changes() = 1
                """,  # noqa: S608 - Only a fixed query fragment is interpolated.
                (*identity, record.external_key, assets),
            ),
        )
        return bool(created)
