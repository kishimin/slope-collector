# Deploy to Sakura AppRun shared

1. Provision a MariaDB 10.11 database appliance on router + switch. Enable
   backups. Use TLS with server identity verification. Confirm which source
   addresses the appliance should allow for AppRun and the collection runner
   before opening access. If GitHub-hosted runner addresses cannot be restricted
   acceptably, use a runner with dedicated egress before enabling collection.
2. Build the release image with `docker build --platform linux/amd64 -t REGISTRY/slope-collector:VERSION .`
   and push it to the registry configured in AppRun. Use the release tag as
   VERSION.
3. From a network allowed by the database, run the same image with a private
   environment file and the migration command:
   `docker run --rm --env-file PRIVATE_ENV REGISTRY/slope-collector:VERSION /app/.venv/bin/alembic upgrade head`.
   Use a separate migration credential and a restricted runtime user.
4. Deploy the image to AppRun on port 8080 with HTTP health check `/health`.
   Set `ENVIRONMENT=production`, `DEBUG=false`, `DATABASE_URL` and
   `COLLECTION_CONTROL_TOKEN`. Supply the trusted CA if required by the DB
   certificate. The CA file must be available to every client using that DSN.
   Confirm that anonymous requests to `/collection-controls` return 401 and
   that authenticated requests return the stored controls.
5. Configure the production GitHub environment and its `COLLECTOR_ENV` secret
   from the private collector configuration, including the TLS database URL
   and settings for `source_a`, `source_b`, and `source_c`. The workflow runs
   the default sources first and then `source_c`. Once it is on main, set the repository
   variable `COLLECTION_ENABLED=true` and run **Daily collection** manually.
   Confirm it exits successfully and records reach the expected database.
   The schedule targets 03:00 JST. Use this workflow as the sole daily trigger
   and stop the existing daily timer before enabling it. Run historical
   backfills separately while daily collection is disabled and idle.

The workflow runs daily collection only. Automatic recovery needs its own
runner and private probe configuration. Use manual pause and resume until
automatic recovery is configured and verified.

See the [AppRun FAQ](https://manual.sakura.ad.jp/cloud/apprun/faq.html) and the
[database appliance guide](https://manual.sakura.ad.jp/cloud/appliance/database/about.html).
