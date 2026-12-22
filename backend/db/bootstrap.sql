-- Application-owned bootstrap, applied transactionally by `technocraft setup`.
-- Schema changes preserve existing source records.
create schema if not exists pipeline;
create schema if not exists feast_offline;
create schema if not exists feast_online;
create schema if not exists feast_registry;
revoke all on schema pipeline, feast_offline, feast_online, feast_registry from public;

do $$ begin
    if not exists (select from pg_roles where rolname = 'technocraft_runtime') then
        create role technocraft_runtime nologin;
    end if;
    if not exists (select from pg_roles where rolname = 'technocraft_cdc') then
        create role technocraft_cdc nologin;
    end if;
end $$;

create table if not exists public.training_labels (
    merchant_id text not null,
    date date not null,
    is_anomaly smallint not null check (is_anomaly in (0, 1)),
    anomaly_type text not null,
    primary key (merchant_id, date)
);
create table if not exists public.training_transactions (
    id bigint generated always as identity primary key,
    merchant_id text not null,
    masked_pan text not null,
    transaction_date timestamp without time zone not null,
    amount numeric(18, 2),
    payment_channel text,
    transaction_status text not null,
    merchant_category text,
    transaction_day date generated always as (transaction_date::date) stored
);
-- Older imports contain the six operational fields without a card column
-- or generated day. Add only the calendar projection; do not restore card data.
alter table public.training_transactions
    add column if not exists transaction_day date
    generated always as (transaction_date::date) stored;
alter table public.training_transactions
    drop constraint if exists training_transactions_daily_label_fk;

-- Existing records are training data. Rerunning setup never relabels live/test records.
do $$ begin
    if not exists (
        select from information_schema.columns where table_schema = 'public'
        and table_name = 'training_transactions' and column_name = 'source_split'
    ) then
        alter table public.training_transactions
            add column source_split text not null default 'live'
            check (source_split in ('train', 'test', 'live'));
        update public.training_transactions set source_split = 'train';
    end if;
end $$;
alter table public.training_transactions
    add column if not exists ingested_at timestamptz not null default clock_timestamp();
create index if not exists training_transactions_merchant_day_idx
    on public.training_transactions (merchant_id, transaction_day);
create index if not exists training_transactions_date_idx
    on public.training_transactions (transaction_date);

create table if not exists pipeline.artifacts (
    version text primary key,
    checksum text not null,
    manifest jsonb not null,
    created_at timestamptz not null default now()
);
create table if not exists pipeline.cleaned_transactions (
    version text not null references pipeline.artifacts(version),
    transaction_id bigint not null,
    fingerprint text not null,
    merchant_id text not null,
    event_timestamp timestamptz not null,
    transaction_day date not null,
    amount numeric not null,
    categories jsonb not null,
    quality_flags jsonb not null,
    source_split text not null,
    created_at timestamptz not null default now(),
    published_at timestamptz,
    primary key (version, transaction_id),
    unique (version, fingerprint)
);
create table if not exists pipeline.transaction_results (
    version text not null references pipeline.artifacts(version),
    source_id bigint not null,
    canonical_id bigint,
    state text not null check (state in ('pending','published','duplicate','quarantined','unsupported')),
    reason text,
    quality_flags jsonb not null default '[]',
    processed_at timestamptz not null default now(),
    primary key (version, source_id)
);
create table if not exists pipeline.labels (
    merchant_id text not null,
    date date not null,
    is_anomaly smallint not null check (is_anomaly in (0, 1)),
    anomaly_type text not null,
    primary key (merchant_id, date)
);
create table if not exists pipeline.events (
    version text not null,
    topic text not null,
    partition integer not null,
    "offset" bigint not null,
    source_table text,
    state text not null,
    reason text,
    snapshot boolean not null default false,
    source_time timestamptz,
    processed_at timestamptz not null default now(),
    primary key (version, topic, partition, "offset")
);
create index if not exists pipeline_events_recent_idx on pipeline.events (processed_at desc);
create index if not exists pipeline_pending_publication_idx
    on pipeline.cleaned_transactions (version, transaction_id) where published_at is null;
create index if not exists pipeline_monitoring_day_idx
    on pipeline.cleaned_transactions (version, transaction_day);
create index if not exists pipeline_monitoring_merchant_day_idx
    on pipeline.cleaned_transactions (version, merchant_id, transaction_day);
create table if not exists pipeline.worker_state (
    consumer_group text primary key,
    version text not null,
    heartbeat_at timestamptz not null default now(),
    state text not null,
    retry_count integer not null default 0,
    error_code text
);
-- Profiling snapshots are separate from the immutable preprocessing/AI artifacts.
create table if not exists pipeline.profiling_runs (
    id bigint generated always as identity primary key,
    version text not null references pipeline.artifacts(version),
    fingerprint text not null,
    state text not null check (state in ('completed', 'insufficient_data')),
    start_date date not null,
    end_date date not null check (end_date >= start_date),
    cutoff_at timestamptz not null,
    created_at timestamptz not null default now(),
    config jsonb not null,
    quality jsonb not null,
    cluster_count integer not null check (cluster_count >= 0),
    merchant_count integer not null check (merchant_count >= 0),
    duration_ms integer not null check (duration_ms >= 0)
);
create index if not exists profiling_runs_latest_idx
    on pipeline.profiling_runs (version, id desc);
create table if not exists pipeline.profiling_clusters (
    run_id bigint not null references pipeline.profiling_runs(id) on delete cascade,
    cluster_id integer not null check (cluster_id > 0),
    payload jsonb not null,
    primary key (run_id, cluster_id)
);
create table if not exists pipeline.profiling_memberships (
    run_id bigint not null references pipeline.profiling_runs(id) on delete cascade,
    merchant_id text not null,
    cluster_id integer,
    payload jsonb not null,
    primary key (run_id, merchant_id),
    foreign key (run_id, cluster_id)
        references pipeline.profiling_clusters(run_id, cluster_id)
);
create index if not exists profiling_memberships_group_idx
    on pipeline.profiling_memberships (run_id, cluster_id, merchant_id);
-- Detection input receipts are committed with the CDC ledger, including records the
-- operational cleaner rejects. The model has its own independent cleaning contract.
create table if not exists pipeline.detection_revisions (
    version text primary key references pipeline.artifacts(version),
    revision bigint not null default 0,
    completed_revision bigint not null default 0
);
create table if not exists pipeline.detection_receipts (
    version text not null references pipeline.artifacts(version),
    source_id bigint not null,
    primary key (version, source_id)
);
create table if not exists pipeline.detection_references (
    version text primary key references pipeline.artifacts(version),
    cutoff date not null,
    source_ids bigint[] not null,
    labels jsonb not null,
    checksum text not null,
    created_at timestamptz not null default now()
);
create table if not exists pipeline.detection_runs (
    id uuid primary key,
    version text not null references pipeline.artifacts(version),
    revision bigint not null,
    cutoff date not null,
    fingerprint text not null,
    state text not null check (state in ('running', 'completed', 'failed')),
    created_at timestamptz not null default now(),
    completed_at timestamptz,
    lineage jsonb not null,
    meta jsonb,
    error_code text
);
create index if not exists detection_runs_latest_idx
    on pipeline.detection_runs (version, completed_at desc) where state = 'completed';
create table if not exists pipeline.intraday_snapshots (
    version text primary key references pipeline.artifacts(version),
    id uuid not null,
    day date not null,
    evaluated_through timestamptz,
    state text not null check (state in ('current', 'ingestion_delayed')),
    items jsonb not null,
    published_at timestamptz not null default clock_timestamp()
);
create table if not exists pipeline.detection_insights (
    run_id uuid not null references pipeline.detection_runs(id) on delete cascade,
    kind text not null,
    payload jsonb not null,
    published_at timestamptz not null default clock_timestamp(),
    primary key (run_id, kind)
);
create index if not exists detection_insights_kind_idx
    on pipeline.detection_insights (kind, published_at desc);
create index if not exists transaction_results_processed_idx
    on pipeline.transaction_results (version, processed_at desc);
create index if not exists cleaned_transactions_published_idx
    on pipeline.cleaned_transactions (version, published_at desc) where published_at is not null;
create table if not exists pipeline.detection_coverage (
    run_id uuid not null references pipeline.detection_runs(id) on delete cascade,
    source_id bigint not null,
    state text not null,
    merchant_id text,
    day date,
    primary key (run_id, source_id)
);
create table if not exists pipeline.detection_days (
    run_id uuid not null references pipeline.detection_runs(id) on delete cascade,
    merchant_id text not null,
    day date not null,
    payload jsonb not null,
    primary key (run_id, merchant_id, day)
);
create index if not exists detection_days_episode_idx
    on pipeline.detection_days (run_id, (payload->>'episode_id'), day)
    where payload->>'episode_id' is not null;
create table if not exists pipeline.detection_episodes (
    id text primary key,
    run_id uuid not null references pipeline.detection_runs(id) on delete cascade,
    merchant_id text not null,
    start_date date not null,
    end_date date not null,
    score double precision not null,
    payload jsonb not null,
    explanation jsonb not null,
    facts jsonb not null
);
create index if not exists detection_episodes_page_idx
    on pipeline.detection_episodes (run_id, score desc, start_date, id);
-- Administrator accounts that receive critical-anomaly email alerts (alerts.py).
create table if not exists pipeline.admin_accounts (
    id uuid primary key default gen_random_uuid(),
    name text not null check (length(name) between 1 and 120),
    email text not null check (length(email) between 3 and 320),
    receives_alerts boolean not null default true,
    created_at timestamptz not null default now()
);
create unique index if not exists admin_accounts_email_idx
    on pipeline.admin_accounts (lower(email));
-- One row per alerted episode (stable key across detection runs): sent once, failures retried.
create table if not exists pipeline.alert_notifications (
    alert_key text primary key,
    episode_id text not null,
    run_id uuid,
    merchant_id text not null,
    start_date date not null,
    end_date date not null,
    anomaly_type text not null,
    score double precision not null,
    state text not null check (state in ('sent', 'failed')),
    recipients integer not null default 0,
    attempts integer not null default 0,
    error text,
    sent_at timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
create index if not exists alert_notifications_recent_idx
    on pipeline.alert_notifications (updated_at desc);
create table if not exists feast_offline.detection_features_v1 (
    row_key text primary key,
    run_id uuid not null references pipeline.detection_runs(id) on delete cascade,
    kind text not null check (kind in ('day', 'transaction')),
    event_timestamp timestamptz not null,
    payload jsonb not null
);
create index if not exists detection_features_snapshot_idx
    on feast_offline.detection_features_v1 (run_id, kind);
create table if not exists pipeline.cdc_heartbeat (
    id integer primary key,
    updated_at timestamptz not null
);
insert into pipeline.cdc_heartbeat values (1, now()) on conflict (id) do nothing;
create table if not exists pipeline.debezium_signal (
    id text primary key,
    type varchar(32) not null,
    data text
);

grant usage on schema public, pipeline, feast_offline, feast_online, feast_registry
    to technocraft_runtime;
-- Feast's DataFrame historical joins create short-lived entity tables in this private schema.
grant create on schema feast_offline to technocraft_runtime;
grant select on public.training_transactions, public.training_labels to technocraft_runtime;
grant select, insert, update, delete on all tables in schema pipeline to technocraft_runtime;
grant usage on schema public, pipeline to technocraft_cdc;
grant select on public.training_transactions, public.training_labels,
    pipeline.cdc_heartbeat, pipeline.debezium_signal to technocraft_cdc;
grant insert, update on pipeline.cdc_heartbeat to technocraft_cdc;
do $$ begin
    execute format('grant temporary on database %I to technocraft_runtime', current_database());
end $$;

-- Only the trusted backend/CDC role groups can read source records.
alter table public.training_transactions enable row level security;
alter table public.training_labels enable row level security;
do $$ declare target text; begin
    foreach target in array array['training_transactions', 'training_labels'] loop
        execute format('revoke all on public.%I from public', target);
        if not exists (select from pg_policies where schemaname = 'public'
                       and tablename = target and policyname = 'backend_read') then
            execute format('create policy backend_read on public.%I for select '
                           'to technocraft_runtime,technocraft_cdc using (true)', target);
        end if;
        execute format('alter policy backend_read on public.%I '
                       'to technocraft_runtime,technocraft_cdc', target);
    end loop;
end $$;

do $$ begin
    if not exists (select from pg_policies where schemaname = 'pipeline'
                   and tablename = 'cdc_heartbeat' and policyname = 'cdc_access') then
        create policy cdc_access on pipeline.cdc_heartbeat to technocraft_cdc
            using (true) with check (true);
    end if;
    if not exists (select from pg_policies where schemaname = 'pipeline'
                   and tablename = 'debezium_signal' and policyname = 'cdc_read') then
        create policy cdc_read on pipeline.debezium_signal for select to technocraft_cdc
            using (true);
    end if;
end $$;

do $$ declare target record; begin
    for target in select tablename from pg_tables where schemaname = 'pipeline' loop
        execute format('alter table pipeline.%I enable row level security', target.tablename);
        if not exists (select from pg_policies where schemaname = 'pipeline'
                       and tablename = target.tablename and policyname = 'backend_access') then
            execute format('create policy backend_access on pipeline.%I '
                           'to technocraft_runtime using (true) with check (true)', target.tablename);
        end if;
    end loop;
end $$;

-- Preserve the frozen-reference integrity check across fast scheduler cycles.
create table if not exists pipeline.source_mutations (
    id boolean primary key check (id),
    revision bigint not null
);
insert into pipeline.source_mutations values (true,0) on conflict do nothing;
grant select, update on pipeline.source_mutations to technocraft_runtime;
alter table pipeline.source_mutations enable row level security;
do $$ begin
    if not exists (select from pg_policies where schemaname='pipeline'
                   and tablename='source_mutations' and policyname='backend_access') then
        create policy backend_access on pipeline.source_mutations to technocraft_runtime
            using (true) with check (true);
    end if;
end $$;
create or replace function pipeline.record_source_mutation() returns trigger
language plpgsql set search_path = pg_catalog as $$
begin
    update pipeline.source_mutations set revision=revision+1 where id;
    return null;
end $$;
create or replace trigger record_source_mutation
    after update or delete or truncate on public.training_transactions
    for each statement execute function pipeline.record_source_mutation();
