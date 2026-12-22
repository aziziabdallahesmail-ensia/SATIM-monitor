-- Keep aggregates and their canonical inputs in the same transaction.
create table if not exists pipeline.merchant_hourly_metrics (
    version text not null references pipeline.artifacts(version),
    day date not null,
    merchant_id text not null,
    source_split text not null,
    category text not null,
    channel text not null,
    status text not null,
    hour integer not null,
    payments bigint not null,
    amount numeric not null,
    primary key (version, day, merchant_id, source_split, category, channel, status, hour)
);
alter table pipeline.merchant_hourly_metrics enable row level security;
grant select, insert, update on pipeline.merchant_hourly_metrics to technocraft_runtime;
do $$ begin
    if not exists (select from pg_policies where schemaname = 'pipeline'
                   and tablename = 'merchant_hourly_metrics' and policyname = 'backend_access') then
        create policy backend_access on pipeline.merchant_hourly_metrics
            to technocraft_runtime using (true) with check (true);
    end if;
end $$;

create table if not exists pipeline.merchant_daily_metrics (
    version text not null references pipeline.artifacts(version),
    day date not null,
    merchant_id text not null,
    source_split text not null,
    category text not null,
    channel text not null,
    status text not null,
    payments bigint not null,
    amount numeric not null,
    primary key (version, day, merchant_id, source_split, category, channel, status)
);
alter table pipeline.merchant_daily_metrics enable row level security;
grant select, insert, update on pipeline.merchant_daily_metrics to technocraft_runtime;
do $$ begin
    if not exists (select from pg_policies where schemaname='pipeline'
                   and tablename='merchant_daily_metrics' and policyname='backend_access') then
        create policy backend_access on pipeline.merchant_daily_metrics
            to technocraft_runtime using (true) with check (true);
    end if;
end $$;

create or replace function pipeline.add_activity_metrics() returns trigger
language plpgsql set search_path = pg_catalog as $$
begin
    insert into pipeline.merchant_hourly_metrics as m
    select version, transaction_day, merchant_id, source_split,
           coalesce(categories->>'merchant_category', 'Unknown'),
           coalesce(categories->>'payment_channel', 'Unknown'),
           coalesce(categories->>'transaction_status', 'Unknown'),
           extract(hour from timezone('Africa/Algiers', event_timestamp))::int,
           count(*), sum(amount)
    from new_payments group by 1,2,3,4,5,6,7,8
    on conflict (version,day,merchant_id,source_split,category,channel,status,hour)
    do update set payments=m.payments+excluded.payments, amount=m.amount+excluded.amount;
    insert into pipeline.merchant_daily_metrics as m
    select version, transaction_day, merchant_id, source_split,
           coalesce(categories->>'merchant_category','Unknown'),
           coalesce(categories->>'payment_channel','Unknown'),
           coalesce(categories->>'transaction_status','Unknown'),
           count(*),sum(amount)
    from new_payments group by 1,2,3,4,5,6,7
    on conflict (version,day,merchant_id,source_split,category,channel,status)
    do update set payments=m.payments+excluded.payments, amount=m.amount+excluded.amount;
    return null;
end $$;

-- Excludes concurrent writes during the one-time backfill.
lock table pipeline.cleaned_transactions in share row exclusive mode;
do $$ begin
    if not exists (select from pg_trigger where
                   tgrelid='pipeline.cleaned_transactions'::regclass
                   and tgname='publish_activity_metrics') then
        insert into pipeline.merchant_hourly_metrics
        select version, transaction_day, merchant_id, source_split,
               coalesce(categories->>'merchant_category', 'Unknown'),
               coalesce(categories->>'payment_channel', 'Unknown'),
               coalesce(categories->>'transaction_status', 'Unknown'),
               extract(hour from timezone('Africa/Algiers', event_timestamp))::int,
               count(*), sum(amount)
        from pipeline.cleaned_transactions group by 1,2,3,4,5,6,7,8;
        create trigger publish_activity_metrics after insert on pipeline.cleaned_transactions
            referencing new table as new_payments for each statement
            execute function pipeline.add_activity_metrics();
    end if;
    if not exists (select from pipeline.merchant_daily_metrics limit 1) then
        insert into pipeline.merchant_daily_metrics
        select version,day,merchant_id,source_split,category,channel,status,
               sum(payments),sum(amount)
        from pipeline.merchant_hourly_metrics group by 1,2,3,4,5,6,7;
    end if;
end $$;

create index if not exists live_payment_created_idx
    on pipeline.cleaned_transactions (version, created_at) where source_split='live';
create index if not exists detection_days_run_day_idx
    on pipeline.detection_days (run_id, day, merchant_id);

-- Intraday checkpoints are minute-aligned and use only published payments.
create table if not exists pipeline.published_payment_minutes (
    version text not null references pipeline.artifacts(version),
    day date not null,
    merchant_id text not null,
    source_split text not null,
    minute integer not null,
    category text not null,
    payments bigint not null,
    declined bigint not null,
    primary key (version, day, merchant_id, source_split, minute, category)
);
alter table pipeline.published_payment_minutes enable row level security;
grant select, insert, update on pipeline.published_payment_minutes to technocraft_runtime;
do $$ begin
    if not exists (select from pg_policies where schemaname='pipeline'
                   and tablename='published_payment_minutes' and policyname='backend_access') then
        create policy backend_access on pipeline.published_payment_minutes
            to technocraft_runtime using (true) with check (true);
    end if;
end $$;
create or replace function pipeline.add_published_minutes() returns trigger
language plpgsql set search_path=pg_catalog as $$
begin
    insert into pipeline.published_payment_minutes as m
    select n.version,n.transaction_day,n.merchant_id,n.source_split,
           extract(hour from clock)::int * 60 + extract(minute from clock)::int,
           coalesce(n.categories->>'merchant_category','Unknown'),
           sum(case when n.published_at is null then -1 else 1 end),
           coalesce(sum(case when n.published_at is null then -1 else 1 end)
               filter (where lower(n.categories->>'transaction_status')='declined'),0)
    from next_payments n join previous_payments p using (version,transaction_id)
    cross join lateral (select timezone('Africa/Algiers',n.event_timestamp) as clock) t
    where (n.published_at is null) <> (p.published_at is null)
      and n.source_split <> 'test'
    group by 1,2,3,4,5,6
    on conflict (version,day,merchant_id,source_split,minute,category)
    do update set payments=m.payments+excluded.payments, declined=m.declined+excluded.declined;
    return null;
end $$;
do $$ begin
    if not exists (select from pg_trigger where
                   tgrelid='pipeline.cleaned_transactions'::regclass
                   and tgname='publish_activity_minutes') then
        insert into pipeline.published_payment_minutes
        select version,transaction_day,merchant_id,source_split,
               extract(hour from clock)::int * 60 + extract(minute from clock)::int,
               coalesce(categories->>'merchant_category','Unknown'),
               count(*),count(*) filter(where lower(categories->>'transaction_status')='declined')
        from pipeline.cleaned_transactions
        cross join lateral (select timezone('Africa/Algiers',event_timestamp) as clock) t
        where published_at is not null and source_split<>'test'
        group by 1,2,3,4,5,6;
        create trigger publish_activity_minutes after update on pipeline.cleaned_transactions
            referencing old table as previous_payments new table as next_payments
            for each statement execute function pipeline.add_published_minutes();
    end if;
end $$;

create index if not exists detection_flagged_day_idx
    on pipeline.detection_days (run_id, day, merchant_id) where payload->>'is_anomaly'='1';

create index if not exists cleaned_latest_event_idx
    on pipeline.cleaned_transactions (version, event_timestamp desc, transaction_id);

-- Exact backlog counts without recounting both ledgers on every panel request.
create table if not exists pipeline.payment_ledger_counts (
    ledger text not null,
    version text not null,
    entries bigint not null,
    primary key (ledger, version)
);
alter table pipeline.payment_ledger_counts enable row level security;
grant select on pipeline.payment_ledger_counts to technocraft_runtime;
do $$ begin
    if not exists (select from pg_policies where schemaname='pipeline'
                   and tablename='payment_ledger_counts' and policyname='backend_read') then
        create policy backend_read on pipeline.payment_ledger_counts for select
            to technocraft_runtime using (true);
    end if;
end $$;

-- The writer can insert source payments without having access to private aggregates.
create or replace function pipeline.count_received_payments() returns trigger
language plpgsql security definer set search_path=pg_catalog as $$
begin
    if tg_op='INSERT' then
        update pipeline.payment_ledger_counts set entries=entries+(select count(*) from ledger_rows)
            where ledger='source' and version='';
    elsif tg_op='DELETE' then
        update pipeline.payment_ledger_counts set entries=entries-(select count(*) from ledger_rows)
            where ledger='source' and version='';
    else
        update pipeline.payment_ledger_counts set entries=0 where ledger='source' and version='';
    end if;
    return null;
end $$;
revoke execute on function pipeline.count_received_payments() from public;

create or replace function pipeline.count_processed_payments() returns trigger
language plpgsql security definer set search_path=pg_catalog as $$
begin
    if tg_op='TRUNCATE' then
        delete from pipeline.payment_ledger_counts where ledger='processed';
    else
        insert into pipeline.payment_ledger_counts as current(ledger,version,entries)
        select 'processed',version,count(*) * case when tg_op='DELETE' then -1 else 1 end
        from ledger_rows group by version
        on conflict (ledger,version) do update set entries=current.entries+excluded.entries;
    end if;
    return null;
end $$;
revoke execute on function pipeline.count_processed_payments() from public;

lock table public.training_transactions, pipeline.transaction_results in share row exclusive mode;
do $$ begin
    if not exists (select from pg_trigger where tgname='count_received_insert'
                   and tgrelid='public.training_transactions'::regclass) then
        insert into pipeline.payment_ledger_counts
            select 'source','',count(*) from public.training_transactions;
        create trigger count_received_insert after insert on public.training_transactions
            referencing new table as ledger_rows for each statement
            execute function pipeline.count_received_payments();
        create trigger count_received_delete after delete on public.training_transactions
            referencing old table as ledger_rows for each statement
            execute function pipeline.count_received_payments();
        create trigger count_received_truncate after truncate on public.training_transactions
            for each statement execute function pipeline.count_received_payments();
    end if;
    if not exists (select from pg_trigger where tgname='count_processed_insert'
                   and tgrelid='pipeline.transaction_results'::regclass) then
        insert into pipeline.payment_ledger_counts
            select 'processed',version,count(*) from pipeline.transaction_results group by version;
        create trigger count_processed_insert after insert on pipeline.transaction_results
            referencing new table as ledger_rows for each statement
            execute function pipeline.count_processed_payments();
        create trigger count_processed_delete after delete on pipeline.transaction_results
            referencing old table as ledger_rows for each statement
            execute function pipeline.count_processed_payments();
        create trigger count_processed_truncate after truncate on pipeline.transaction_results
            for each statement execute function pipeline.count_processed_payments();
    end if;
end $$;
