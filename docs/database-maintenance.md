# Correct negative amounts and rebuild local features

`backend/db/normalize_negative_amounts.sql` converts negative values in
`public.training_transactions.amount` to their absolute values in one transaction.
It reports the number corrected and is safe to rerun. Positive values, zeroes,
missing amounts, other source columns and the official CSVs are unchanged.

The connector configuration excludes the generated `transaction_day` source column
so Debezium incremental snapshots select a compatible set of columns. This avoids
the [generated-column snapshot limitation documented by Confluent](https://docs.confluent.io/cloud/current/connectors/cc-postgresql-cdc-source-v2-debezium/cc-postgresql-cdc-source-v2-debezium.html#incremental-snapshots-with-generated-columns-limitation).
If upgrading an existing stack, rebuild the backend image and recreate `initialize`
to register the updated connector configuration before requesting the snapshot.

The CDC pipeline processes inserts and snapshots only. Updating the source does
not replace existing cleaned records or features. A full local rebuild also needs
new preprocessing statistics, detection references/results and profiling snapshots.

`backend/db/reset_feature_store.sql` clears those derived records for **all
preprocessing versions**, plus Feast offline/online data and abandoned historical
join tables. It preserves source tables, Feast registry definitions, schemas,
permissions, CDC signals, replication slots and Kafka consumer offsets. This is a
maintenance operation, not a routine restart; keep readers and writers stopped
while derived data is empty. Do not run it against a shared or production database.

Run commands from the repository root using the existing private `.env`:

1. Stop the analytical workers and save a restricted database backup outside the
   repository. Leave the feature worker running so it can drain correction events.

   ```bash
   docker compose stop profiling detection intraday insights
   umask 077
   backup_dir=$(mktemp -d /tmp/technocraft-amount-repair.XXXXXX)
   docker compose exec -T postgres sh -c \
     'pg_dump -U postgres -d "$POSTGRES_DB" -Fc' > "$backup_dir/before.dump"
   ```

2. Apply the correction with errors treated as failures:

   ```bash
   docker compose exec -T postgres sh -c \
     'psql -X -v ON_ERROR_STOP=1 -U postgres -d "$POSTGRES_DB"' \
     < backend/db/normalize_negative_amounts.sql
   ```

3. Wait for Debezium to acknowledge the correction WAL and the feature worker to
   consume all source-topic records. Inspect `/pipeline/status` for a running
   connector and zero lag. The correction update events are expected to be marked
   `unsupported_source_mutation`; the following reset removes that old ledger.
   Before proceeding, confirm that the transaction topic's latest offset has
   advanced by the reported correction count and its committed offset matches.
   If other source writers are active, pause them for the entire maintenance window.

4. Stop the feature worker and API, then clear derived state:

   ```bash
   docker compose stop worker backend
   docker compose exec -T postgres sh -c \
     'psql -X -v ON_ERROR_STOP=1 -U postgres -d "$POSTGRES_DB"' \
     < backend/db/reset_feature_store.sql
   docker compose run --rm --no-deps -T backend \
     uv run --frozen --no-dev --no-sync technocraft fit
   docker compose run --rm --no-deps -T backend \
     uv run --frozen --no-dev --no-sync technocraft feast-apply
   ```

5. Start the consumer at its existing drained position and request a fresh snapshot
   of the corrected source. Do not replay the old Kafka snapshot: it contains the
   original negative values.

   ```bash
   docker compose start worker
   docker compose run --rm --no-deps -T backend \
     uv run --frozen --no-dev --no-sync technocraft snapshot --confirm
   docker compose run --rm --no-deps -T backend \
     uv run --frozen --no-dev --no-sync technocraft status
   ```

6. Wait until every source transaction is accounted for, all labels are ingested,
   and pending publications and consumer lag are zero. Start the API and analytical
   workers; wait for profiling and detection to complete their new runs:

   ```bash
   docker compose start backend profiling detection intraday insights
   docker compose exec -T backend \
     uv run --frozen --no-dev --no-sync technocraft status
   ```

Verify that negative amounts are absent from the source, cleaned records and Feast
transaction features; compare offline and online amounts for corrected rows.
The reset deliberately removes the old immutable artifacts before refitting them.
Outside this explicit full rebuild, use a new preprocessing version for changed
artifacts.
