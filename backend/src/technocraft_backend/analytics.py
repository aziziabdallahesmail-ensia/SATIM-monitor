"""Read-only SQLModel queries over canonical, versioned PostgreSQL records."""

from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta

from fastapi import HTTPException
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import URL, Time, case, cast, distinct, func, text, union
from sqlmodel import Session, create_engine, select

from .models import CleanTransaction as T
from .models import DailyLabel, TransactionResult, WorkerState
from .preprocessing import LOCAL_TIME
from .schemas import (
    ActivityFilters,
    Breakdown,
    Context,
    Coverage,
    FilterOptions,
    Freshness,
    GroupMetrics,
    Merchant,
    MerchantDetail,
    MerchantList,
    Metrics,
    Summary,
    Transaction,
    TransactionContext,
    TransactionDetail,
    TransactionList,
    TrendPoint,
    Trends,
    filter_values,
)


def make_engine(dsn: str):
    """Accept libpq URLs/DSNs, preserving SSL and percent-encoded credentials.

    Disable prepared statements for optional transaction-pooling compatibility.
    Small bounded pools avoid exhausting PostgreSQL's available connections.
    """
    params = conninfo_to_dict(dsn)
    return create_engine(
        URL.create("postgresql+psycopg"),
        connect_args={**params, "connect_timeout": 10, "prepare_threshold": None},
        pool_size=2,
        max_overflow=2,
        pool_timeout=10,
        pool_pre_ping=True,
        hide_parameters=True,
    )


class AnalyticsDatabase:
    def __init__(self, dsn: str):
        self.engine = make_engine(dsn)

    @contextmanager
    def session(self):
        # A consistent snapshot keeps totals/pages and comparisons coherent during ingestion.
        with self.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            with Session(conn) as session:
                session.connection().exec_driver_sql("SET TRANSACTION READ ONLY")
                session.connection().exec_driver_sql("SET LOCAL statement_timeout = '10s'")
                yield session

    def close(self):
        self.engine.dispose()


def dimension(name):
    return T.merchant_id if name == "merchant_id" else T.categories[name].astext


def aggregates():
    return [
        func.count().label("transaction_count"),
        func.coalesce(func.sum(T.amount), 0).label("total_amount"),
        func.avg(T.amount).label("average_amount"),
        func.count(distinct(T.merchant_id)).label("active_merchants"),
        func.coalesce(
            func.sum(case((func.lower(dimension("transaction_status")) == "accepted", 1), else_=0)),
            0,
        ).label("accepted_count"),
        func.coalesce(
            func.sum(case((func.lower(dimension("transaction_status")) == "declined", 1), else_=0)),
            0,
        ).label("declined_count"),
    ]


def metric_values(row):
    values = dict(row)
    count = values["transaction_count"]
    values["declined_rate"] = values["declined_count"] / count if count else None
    return values


def search_condition(column, value):
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(f"%{escaped}%", escape="\\")


class Analytics:
    def __init__(self, session: Session, settings):
        self.session = session
        self.settings = settings
        self.version = settings.version

    def conditions(self, filters, *, period=True):
        result = [T.version == self.version]
        for name in ("merchant_id", "merchant_category", "payment_channel", "transaction_status"):
            if values := filter_values(getattr(filters, name)):
                result.append(dimension(name).in_(values))
        if splits := filter_values(filters.source_split):
            result.append(T.source_split.in_(splits))
        if period:
            if filters.start_date:
                result.append(T.transaction_day >= filters.start_date)
            if filters.end_date:
                result.append(T.transaction_day <= filters.end_date)
        return result

    def context(self, filters: ActivityFilters) -> Context:
        coverage_conditions = [T.version == self.version]
        splits = filter_values(filters.source_split)
        if splits:
            coverage_conditions.append(T.source_split.in_(splits))
        first, last = self.session.exec(
            select(func.min(T.transaction_day), func.max(T.transaction_day)).where(
                *coverage_conditions
            )
        ).one()
        if splits is None or "train" in splits:
            label_first, label_last = self.session.exec(
                select(func.min(DailyLabel.date), func.max(DailyLabel.date))
            ).one()
            first = min([d for d in (first, label_first) if d], default=None)
            last = max([d for d in (last, label_last) if d], default=None)
        end = filters.end_date or last or datetime.now(LOCAL_TIME).date()
        if filters.start_date and not filters.end_date and filters.start_date > end:
            end = filters.start_date
        start = filters.start_date or max(
            first or end - timedelta(days=29), end - timedelta(days=29)
        )
        start = min(start, end)
        if (end - start).days >= 366:
            raise HTTPException(422, "Select at most 366 days")
        effective = filters.model_copy(update={"start_date": start, "end_date": end})
        latest = self.session.exec(
            select(func.max(T.event_timestamp)).where(T.version == self.version)
        ).one()
        published = self.session.exec(
            select(func.max(T.published_at)).where(T.version == self.version)
        ).one()
        processed = self.session.exec(
            select(func.max(TransactionResult.processed_at)).where(
                TransactionResult.version == self.version
            )
        ).one()
        worker = self.session.exec(
            select(WorkerState).where(
                WorkerState.version == self.version,
                WorkerState.consumer_group == self.settings.consumer_group,
            )
        ).first()
        pending = (
            self.session.exec(
                select(T.transaction_id)
                .where(T.version == self.version, T.published_at.is_(None))
                .limit(1)
            ).first()
            is not None
        )
        if not pending:
            pending = self.session.execute(
                text("""select coalesce((select entries from pipeline.payment_ledger_counts
                                         where ledger='source' and version=''),0)
                        > coalesce((select entries from pipeline.payment_ledger_counts
                                    where ledger='processed' and version=:version),0)"""),
                {"version": self.version},
            ).scalar_one()
        state = "empty"
        if latest is not None:
            state = "stale"
            if (
                worker
                and worker.state in ("running", "retrying")
                and datetime.now(UTC) - worker.heartbeat_at <= timedelta(seconds=30)
            ):
                state = "current" if worker.state == "running" else "catching_up"
        if pending:
            state = "catching_up"
        return Context(
            version=self.version,
            filters=effective,
            coverage=Coverage(start_date=first, end_date=last),
            freshness=Freshness(
                latest_transaction_at=latest,
                last_processed_at=processed,
                last_published_at=published,
                worker_heartbeat_at=worker.heartbeat_at if worker else None,
                state=state,
                data_available=latest is not None,
            ),
        )

    def metrics(self, filters, *extra_conditions):
        row = (
            self.session.execute(
                select(*aggregates())
                .select_from(T)
                .where(*self.conditions(filters), *extra_conditions)
            )
            .mappings()
            .one()
        )
        return Metrics(**metric_values(row))

    def summary(self, context):
        filters = context.filters
        days = (filters.end_date - filters.start_date).days + 1
        previous_end = filters.start_date - timedelta(days=1)
        previous_start = previous_end - timedelta(days=days - 1)
        previous_filters = filters.model_copy(
            update={"start_date": previous_start, "end_date": previous_end}
        )
        current, previous = self.metrics(filters), self.metrics(previous_filters)
        changes = {}
        for name in Metrics.model_fields:
            now, before = getattr(current, name), getattr(previous, name)
            changes[name] = (
                float((now - before) / abs(before) * 100)
                if now is not None and before not in (None, 0)
                else None
            )
        return Summary(
            context=context,
            current=current,
            previous=previous,
            previous_period=Coverage(start_date=previous_start, end_date=previous_end),
            change_percent=changes,
        )

    def trends(self, context, granularity):
        filters = context.filters
        if granularity == "hourly" and (filters.end_date - filters.start_date).days >= 31:
            raise HTTPException(422, "Hourly trends support at most 31 days")
        bucket = func.date_trunc(
            "hour" if granularity == "hourly" else "day",
            func.timezone("Africa/Algiers", T.event_timestamp),
        )
        rows = self.session.execute(
            select(bucket.label("bucket"), *aggregates())
            .where(*self.conditions(filters))
            .group_by(bucket)
            .order_by(bucket)
        ).mappings()
        values = {
            row["bucket"]: metric_values({k: v for k, v in row.items() if k != "bucket"})
            for row in rows
        }
        cursor = datetime.combine(filters.start_date, time.min)
        end = datetime.combine(filters.end_date + timedelta(days=1), time.min)
        step = timedelta(hours=1) if granularity == "hourly" else timedelta(days=1)
        points = []
        while cursor < end:
            points.append(
                TrendPoint(timestamp=cursor.replace(tzinfo=LOCAL_TIME), **values.get(cursor, {}))
            )
            cursor += step
        return Trends(context=context, granularity=granularity, items=points)

    def group_rows(self, context, group_by):
        key = dimension(group_by)
        rows = self.session.execute(
            select(key.label("key"), *aggregates())
            .where(*self.conditions(context.filters))
            .group_by(key)
            .order_by(func.count().desc(), key)
        ).mappings()
        return [GroupMetrics(**metric_values(row)) for row in rows]

    def breakdown(self, context, group_by, limit, offset):
        rows = self.group_rows(context, group_by)
        return Breakdown(
            context=context,
            group_by=group_by,
            total_groups=len(rows),
            items=rows[offset : offset + limit],
        )

    def filter_options(self, context):
        def options(column):
            return list(
                self.session.exec(
                    select(column)
                    .where(*self.conditions(context.filters))
                    .distinct()
                    .order_by(column)
                ).all()
            )

        merchants = options(T.merchant_id)
        if not any(
            (
                context.filters.merchant_category,
                context.filters.payment_channel,
                context.filters.transaction_status,
                context.filters.source_split,
            )
        ):
            labels = select(DailyLabel.merchant_id).where(
                DailyLabel.date >= context.filters.start_date,
                DailyLabel.date <= context.filters.end_date,
            )
            if context.filters.merchant_id:
                labels = labels.where(DailyLabel.merchant_id == context.filters.merchant_id)
            merchants = sorted(set(merchants) | set(self.session.exec(labels).all()))
        return FilterOptions(
            context=context,
            merchant_ids=merchants,
            merchant_categories=options(dimension("merchant_category")),
            payment_channels=options(dimension("payment_channel")),
            transaction_statuses=options(dimension("transaction_status")),
            source_splits=options(T.source_split),
        )

    def merchant_universe(self, filters, q=None):
        query = select(T.merchant_id).where(*self.conditions(filters, period=False))
        if q:
            query = query.where(search_condition(T.merchant_id, q))
        if not any(
            (
                filters.merchant_category,
                filters.payment_channel,
                filters.transaction_status,
                filters.source_split,
            )
        ):
            labels = select(DailyLabel.merchant_id)
            if filters.merchant_id:
                labels = labels.where(DailyLabel.merchant_id == filters.merchant_id)
            if q:
                labels = labels.where(search_condition(DailyLabel.merchant_id, q))
            return union(query, labels).subquery()
        return query.distinct().subquery()

    def merchants(self, context, q, sort_by, order, limit, offset):
        universe = self.merchant_universe(context.filters, q)
        grouped = (
            select(
                T.merchant_id,
                *aggregates(),
                func.array_agg(distinct(dimension("merchant_category"))).label(
                    "merchant_categories"
                ),
                func.array_agg(distinct(dimension("payment_channel"))).label("payment_channels"),
                func.max(T.event_timestamp).label("last_transaction_at"),
            )
            .where(*self.conditions(context.filters))
            .group_by(T.merchant_id)
            .subquery()
        )
        total = self.session.exec(select(func.count()).select_from(universe)).one()
        columns = [universe.c.merchant_id]
        columns.extend(
            func.coalesce(grouped.c[name], 0).label(name)
            if name not in ("average_amount",)
            else grouped.c[name]
            for name in Metrics.model_fields
            if name != "declined_rate"
        )
        columns.extend(
            [
                grouped.c.merchant_categories,
                grouped.c.payment_channels,
                grouped.c.last_transaction_at,
            ]
        )
        sort_column = universe.c.merchant_id if sort_by == "merchant_id" else grouped.c[sort_by]
        sort = sort_column.asc() if order == "asc" else sort_column.desc()
        query = (
            select(*columns)
            .select_from(universe)
            .outerjoin(grouped, universe.c.merchant_id == grouped.c.merchant_id)
        )
        rows = self.session.execute(
            query.order_by(sort.nulls_last(), universe.c.merchant_id).limit(limit).offset(offset)
        ).mappings()
        items = []
        for row in rows:
            values = metric_values(row)
            values["merchant_categories"] = sorted(values["merchant_categories"] or [])
            values["payment_channels"] = sorted(values["payment_channels"] or [])
            items.append(Merchant(**values))
        return MerchantList(context=context, total=total, limit=limit, offset=offset, items=items)

    def merchant_detail(self, context):
        merchants = self.merchants(context, None, "merchant_id", "asc", 1, 0)
        if not merchants.items:
            raise HTTPException(404, "Merchant not found")
        return MerchantDetail(
            merchant=merchants.items[0],
            summary=self.summary(context),
            status_breakdown=self.group_rows(context, "transaction_status"),
            channel_breakdown=self.group_rows(context, "payment_channel"),
        )

    @staticmethod
    def transaction_schema(row):
        return Transaction(
            transaction_id=row.transaction_id,
            merchant_id=row.merchant_id,
            timestamp=row.event_timestamp,
            transaction_day=row.transaction_day,
            amount=row.amount,
            **row.categories,
            quality_flags=row.quality_flags,
            source_split=row.source_split,
            processing_state="published" if row.published_at else "pending",
        )

    def transactions(self, context, sort_by, order, limit, offset):
        conditions = self.conditions(context.filters)
        if self.settings.use_incremental_aggregates:
            filters = context.filters
            total = self.session.execute(
                text("""select coalesce(sum(payments),0)::bigint
                        from pipeline.merchant_daily_metrics
                        where version=:version and day between :start and :end
                        and (cast(:merchant as text) is null or merchant_id=:merchant)
                        and (cast(:split as text) is null or source_split=:split)
                        and (cast(:category as text) is null or category=:category)
                        and (cast(:channel as text) is null or channel=:channel)
                        and (cast(:status as text) is null or status=:status)"""),
                {
                    "version": self.version,
                    "start": filters.start_date,
                    "end": filters.end_date,
                    "merchant": filters.merchant_id,
                    "split": filters.source_split,
                    "category": filters.merchant_category,
                    "channel": filters.payment_channel,
                    "status": filters.transaction_status,
                },
            ).scalar_one()
        else:
            total = self.session.exec(select(func.count()).select_from(T).where(*conditions)).one()
        column = {
            "timestamp": T.event_timestamp,
            "amount": T.amount,
            "merchant_id": T.merchant_id,
            "transaction_id": T.transaction_id,
        }[sort_by]
        sort = column.asc() if order == "asc" else column.desc()
        rows = self.session.exec(
            select(T)
            .where(*conditions)
            .order_by(sort, T.transaction_id)
            .limit(limit)
            .offset(offset)
        ).all()
        return TransactionList(
            context=context,
            total=total,
            limit=limit,
            offset=offset,
            items=[self.transaction_schema(row) for row in rows],
        )

    def transaction_detail(self, source_id):
        result = self.session.get(TransactionResult, (self.version, source_id))
        if result is None:
            raise HTTPException(404, "Transaction not processed")
        row = (
            self.session.get(T, (self.version, result.canonical_id))
            if result.canonical_id
            else None
        )
        return TransactionDetail(
            version=self.version,
            source_id=source_id,
            canonical_id=result.canonical_id,
            is_duplicate=result.canonical_id is not None and source_id != result.canonical_id,
            processing_state=result.state,
            reason=result.reason,
            quality_flags=result.quality_flags,
            transaction=self.transaction_schema(row) if row else None,
        )

    BASELINE_DAYS = 28

    def transaction_context(self, source_id):
        """Compare a payment and its day with the merchant's previous 28 days."""
        detail = self.transaction_detail(source_id)
        tx = detail.transaction
        if tx is None:
            raise HTTPException(404, "Transaction is not part of the clean dataset")
        day = tx.transaction_day
        start = day - timedelta(days=self.BASELINE_DAYS)
        end = day - timedelta(days=1)
        cutoff = None
        if self.settings.simulation_id:
            replay = (
                self.session.execute(
                    text(
                        "select current_day, completed_through, event_time from simulation.run "
                        "where id=:id"
                    ),
                    {"id": self.settings.simulation_id},
                )
                .mappings()
                .first()
            )
            if (
                replay
                and replay["current_day"] == day
                and replay["event_time"]
                and replay["event_time"].date() == day
                and (replay["completed_through"] is None or replay["completed_through"] < day)
            ):
                cutoff = replay["event_time"].replace(tzinfo=LOCAL_TIME)
        else:
            now = datetime.now(LOCAL_TIME)
            if now.date() == day:
                cutoff = now

        reference_days = self.BASELINE_DAYS
        historical_conditions = []
        current_conditions = []
        if cutoff is not None:
            first = self.session.exec(
                select(func.min(T.transaction_day)).where(
                    T.version == self.version, T.merchant_id == tx.merchant_id
                )
            ).one()
            covered = (
                select(T.transaction_day)
                .where(
                    T.version == self.version,
                    T.source_split != "test",
                    T.transaction_day.between(max(start, first or day), end),
                    T.published_at.is_not(None),
                )
                .distinct()
            )
            reference_days = self.session.exec(
                select(func.count()).select_from(covered.subquery())
            ).one()
            historical_conditions = [
                T.transaction_day.in_(covered),
                T.source_split != "test",
                cast(func.timezone("Africa/Algiers", T.event_timestamp), Time) <= cutoff.time(),
            ]
            current_conditions = [T.event_timestamp <= cutoff, T.source_split != "test"]
        usual = self.metrics(
            ActivityFilters(merchant_id=tx.merchant_id, start_date=start, end_date=end),
            *historical_conditions,
        )
        same_day = self.metrics(
            ActivityFilters(merchant_id=tx.merchant_id, start_date=day, end_date=day),
            *current_conditions,
        )

        def level(ratio):
            if ratio is None:
                return None
            return "higher" if ratio >= 1.5 else "lower" if ratio <= 0.5 else "usual"

        per_day = usual.transaction_count / reference_days if reference_days else None
        amount_ratio = (
            float(tx.amount / usual.average_amount)
            if usual.average_amount and usual.average_amount > 0
            else None
        )
        volume_ratio = same_day.transaction_count / per_day if per_day else None
        change = (
            same_day.declined_rate - usual.declined_rate
            if same_day.declined_rate is not None and usual.declined_rate is not None
            else None
        )
        rejection_level = None
        if change is not None and same_day.transaction_count >= 5:
            rejection_level = "higher" if change >= 0.05 else "usual"
        return TransactionContext(
            source_id=source_id,
            merchant_id=tx.merchant_id,
            day=day,
            baseline_start=start,
            baseline_end=end,
            baseline_days=self.BASELINE_DAYS,
            reference_days=reference_days,
            evaluated_through=cutoff,
            usual=usual,
            same_day=same_day,
            usual_transactions_per_day=round(per_day, 2) if per_day is not None else None,
            amount_ratio=round(amount_ratio, 3) if amount_ratio is not None else None,
            amount_level=level(amount_ratio),
            volume_ratio=round(volume_ratio, 3) if volume_ratio is not None else None,
            volume_level=level(volume_ratio),
            rejection_rate_change=round(change, 4) if change is not None else None,
            rejection_level=rejection_level,
        )
