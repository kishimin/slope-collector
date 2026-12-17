# D1 preview

The preview serves the existing read routes from Cloudflare D1. The Python
collector remains the single scraper and continues to write to the production
MariaDB. The preview database contains a point-in-time snapshot.

The additional GET routes are:

- `/sources/{source_id}/history` for group formation and name history.
- `/entities/{entity_id}/profile` for member profile data.

All routes require `Authorization: Bearer <PREVIEW_TOKEN>`. Keep the token in
an untracked local secret file or a Cloudflare Worker secret. The Worker rejects
requests when the token is absent and sends private, non-cacheable responses.

## Validate changes

From the repository root:

```sh
node --check d1/worker.mjs
node --test --experimental-test-coverage d1/worker.test.mjs
npx --yes wrangler@4.175.0 deploy --config d1/wrangler.toml --dry-run
```

For a local Worker, use `wrangler dev --config d1/wrangler.toml` with a local
`PREVIEW_TOKEN` and a D1 database seeded with development fixtures.

## Refresh the snapshot

1. Prepare a private SQLite snapshot and confirm its counts, integrity, and
   foreign keys. Include sources, entities, records, assets, group history,
   and member profiles.
2. Convert it to SQL for D1. Place table and data statements in dependency
   order, keep the indexes, and omit SQLite transaction control statements.
   Keep the resulting SQL outside tracked files.
3. Import into a fresh preview D1 database. A fresh database lets the current
   preview continue serving while the import is verified.
4. Compare table counts against the SQLite snapshot and probe the preview read
   routes. Update only the preview binding after verification.

```sh
npx --yes wrangler@4.175.0 d1 execute <new-preview-db> --remote --file <private-snapshot.sql> --config d1/wrangler.toml
```

The preview provides exact totals as the existing API does. Queries for
`/records` can scan the matching index range to compute totals. Check D1
rows read before moving regular application traffic to this endpoint.

## Daily D1 collection

The new Daily D1 collection workflow uses the production environment's private
`COLLECTOR_ENV` for scraper configuration. It calls the Cloudflare D1 API
directly using the production environment secret `D1_API_TOKEN` and variables
`D1_ACCOUNT_ID` and `D1_DATABASE_ID`. Use a dedicated D1 Write token and keep
it in GitHub's production environment.

Before enabling collection, apply the D1 migrations and copy the current
maintenance pause state into `collection_controls` for all three official
sources. The runner requires those rows to exist and refuses to collect from a
snapshot with unresolved legacy member IDs. Validate the collector with the
current checkpoints before switching clients.

The repository variable `D1_COLLECTION_ENABLED=true` selects the D1 schedule
and disables the MariaDB daily schedule. Both workflows use the same GitHub
concurrency group. Keep the variable unset until D1 credentials and pause states
are configured. The D1 workflow covers incremental daily collection. Existing
manual archive backfills and automatic maintenance recovery still require their
current backend.

Date-free `/records` requests read a stored total. SQLite triggers maintain the
overall and per-member totals in the same transaction as article changes.
Date-filtered requests continue to count matching rows so totals stay exact.
