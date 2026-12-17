# Cloudflare D1 API

The production Worker serves the existing read routes from Cloudflare D1. The Python
collector remains the single scraper and continues to write to the production
MariaDB. Until the D1 collection workflow is active, the D1 database contains a point-in-time snapshot.

The authenticated environment also exposes these GET routes:

- `/sources/{source_id}/history` for group formation and name history.
- `/entities/{entity_id}/profile` for member profile data.

The production URL is https://slope-collector-api.kishimin.workers.dev. The existing
read endpoints accept unauthenticated GET requests. The extra metadata routes require
`Authorization: Bearer <PREVIEW_TOKEN>` when that secret is configured.

After a successful D1 collection run, point the wordcloud Hono backend's
`SLOPE_COLLECTOR_FAST_API_URL` and the Python image generation service's
`SLOPE_COLLECTOR_URL` to the production URL.

## Validate changes

From the repository root:

```sh
node --check d1/worker.mjs
node --test --experimental-test-coverage d1/worker.test.mjs
npx --yes wrangler@4.175.0 deploy --config d1/wrangler.toml --dry-run
```

For a local Worker, use `wrangler dev --config d1/wrangler.toml` with a D1
database seeded with development fixtures. Bind the dev server to loopback.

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
are configured. Run Daily D1 collection manually on main before enabling its
schedule. A manual run uses the same concurrency group as MariaDB collection.
The D1 workflow covers incremental daily collection. Existing
manual archive backfills and automatic maintenance recovery still require their
current backend.

Date-free `/records` requests read a stored total. SQLite triggers maintain the
overall and per-member totals in the same transaction as article changes.
Date-filtered requests continue to count matching rows so totals stay exact.
