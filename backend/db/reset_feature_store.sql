-- LOCAL full rebuild: stop backend, worker, profiling, detection, intraday and insights before running.
-- Deletes derived data for ALL preprocessing versions, including frozen artifacts,
-- detection references/results and profiling snapshots. Back up the database first.
-- Preserves source transactions/labels, Feast definitions, CDC signals/heartbeat,
-- schemas, grants, policies, identity sequences, Kafka offsets and replication slots.
-- Refit, reapply Feast, and request a fresh source snapshot before resuming readers.
begin;
set local lock_timeout = '5s';
set local statement_timeout = '60s';

do $$
declare
    target record;
    feature_tables text;
begin
    -- Interrupted historical reads can leave these disposable entity tables behind.
    for target in
        select tablename from pg_tables
        where schemaname = 'feast_offline'
          and tablename ~ '^feast_entity_df_[0-9a-f]+$'
        order by tablename
    loop
        execute format('drop table feast_offline.%I', target.tablename);
    end loop;

    select string_agg(format('%I.%I', schemaname, tablename), ', '
                      order by schemaname, tablename)
    into feature_tables
    from pg_tables
    where schemaname in ('feast_offline', 'feast_online');

    -- Include every referencing table in one statement; do not use CASCADE.
    execute 'truncate table '
        || coalesce(feature_tables || ', ', '')
        || case when to_regclass('pipeline.merchant_hourly_metrics') is not null
                then 'pipeline.merchant_hourly_metrics, ' else '' end
        || case when to_regclass('pipeline.merchant_daily_metrics') is not null
                then 'pipeline.merchant_daily_metrics, ' else '' end
        || case when to_regclass('pipeline.published_payment_minutes') is not null
                then 'pipeline.published_payment_minutes, ' else '' end
        || 'pipeline.artifacts, pipeline.cleaned_transactions, '
        || 'pipeline.transaction_results, pipeline.labels, pipeline.events, '
        || 'pipeline.worker_state, pipeline.profiling_runs, '
        || 'pipeline.profiling_clusters, pipeline.profiling_memberships, '
        || 'pipeline.detection_revisions, pipeline.detection_receipts, '
        || 'pipeline.detection_references, pipeline.detection_runs, '
        || 'pipeline.detection_coverage, pipeline.detection_days, '
        || 'pipeline.detection_episodes'
        || case when to_regclass('pipeline.detection_insights') is not null
                then ', pipeline.detection_insights' else '' end
        || case when to_regclass('pipeline.intraday_snapshots') is not null
                then ', pipeline.intraday_snapshots' else '' end;
end $$;

commit;
