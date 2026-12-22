"""Opt-in load test for a local Compose stack that uses a disposable performance DB."""

import argparse
import asyncio
import json
import math
import os
import time
from collections import defaultdict
from urllib.parse import urlsplit

import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict

ENDPOINTS = (
    "/live/status?shared=true",
    "/ops/overview/summary",
    "/transactions?source_split=live&limit=10",
    "/ops/merchants?limit=50",
    "/anomalies?limit=50",
    "/detection/intraday",
    "/forecast",
    "/pipeline/status",
)


def percentile(samples, p):
    if not samples:
        return None
    return round(sorted(samples)[max(0, math.ceil(p * len(samples)) - 1)], 2)


async def benchmark(args, db_url, token):
    auth = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=args.api, headers=auth, timeout=15) as client:
        (await client.get("/auth/me")).raise_for_status()
        started = time.monotonic()
        measured = started + args.warmup
        done = measured + args.seconds
        samples = defaultdict(list)
        errors = defaultdict(int)
        publications = []
        inserted = []
        flag = asyncio.Event()

        async def operator(n):
            # Give less frequent diagnostics and forecasts the same traffic pattern as the UI.
            tick = n
            while time.monotonic() < done:
                route = ENDPOINTS[tick % len(ENDPOINTS)]
                begin = time.monotonic()
                try:
                    response = await client.get(route)
                    if response.status_code != 200:
                        errors[(route, response.status_code)] += 1
                    elif begin >= measured:
                        samples[route].append((time.monotonic() - begin) * 1000)
                except httpx.RequestError:
                    errors[(route, "connection")] += 1
                tick += 1
                await asyncio.sleep(max(0, 2 - (time.monotonic() - begin)))

        async def ingest(connection):
            for index in range(args.rate * (args.seconds + args.warmup)):
                await asyncio.sleep(max(0, started + index / args.rate - time.monotonic()))
                cursor = await connection.execute(
                    """insert into public.training_transactions
                    (merchant_id,masked_pan,transaction_date,amount,payment_channel,
                     transaction_status,merchant_category,source_split)
                    values ('MER-' || %s::text,'synthetic',
                            timezone('Africa/Algiers',clock_timestamp()), %s,
                            'Mobile App', %s, 'Retail','live') returning id""",
                    (
                        1000 + index % 500,
                        index % 10000,
                        "Declined" if index % 10 == 0 else "Accepted",
                    ),
                )
                if time.monotonic() >= measured:
                    inserted.append((await cursor.fetchone())[0])
                if flag.is_set():
                    return

        async with await psycopg.AsyncConnection.connect(db_url, autocommit=True) as connection:
            try:
                await asyncio.gather(
                    *(operator(i) for i in range(args.clients)), ingest(connection)
                )
            finally:
                flag.set()
            if inserted:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    cursor = await connection.execute(
                        """select extract(epoch from (c.published_at - t.ingested_at))*1000
                           from public.training_transactions t
                           join pipeline.cleaned_transactions c on c.transaction_id=t.id
                           where t.id=any(%s) and c.version=%s and c.published_at is not null""",
                        (inserted, args.version),
                    )
                    publications = [float(row[0]) for row in await cursor.fetchall()]
                    if len(publications) == len(inserted):
                        break
                    await asyncio.sleep(1)
    report = {
        "http": {
            key: {
                "samples": len(values),
                "median_ms": percentile(values, 0.5),
                "p95_ms": percentile(values, 0.95),
                "p99_ms": percentile(values, 0.99),
            }
            for key, values in sorted(samples.items())
        },
        "http_errors": {f"{key} {code}": count for (key, code), count in errors.items()},
        "published": len(publications),
        "inserted": len(inserted),
        "publication_p95_ms": percentile(publications, 0.95),
    }
    print(json.dumps(report, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--seed", type=int, choices=(100_000, 500_000, 1_000_000))
    parser.add_argument("--clients", type=int, default=20)
    parser.add_argument("--rate", type=int, default=20)
    parser.add_argument("--warmup", type=int, default=120)
    parser.add_argument("--seconds", type=int, default=600)
    parser.add_argument("--version", default="v1")
    args = parser.parse_args()
    dsn = os.environ.get("TEST_DATABASE_URL", "")
    db = conninfo_to_dict(dsn)
    if not db.get("dbname", "").startswith("technocraft_test_performance") or db.get(
        "host"
    ) not in (
        "localhost",
        "127.0.0.1",
    ):
        parser.error("Use a dedicated localhost database named technocraft_test_performance*")
    if urlsplit(args.api).hostname not in ("localhost", "127.0.0.1"):
        parser.error("The benchmark API must be local")
    if min(args.clients, args.seconds) < 1 or min(args.rate, args.warmup) < 0:
        parser.error("Invalid workload")
    if args.seed:
        with psycopg.connect(dsn) as conn:
            if conn.execute(
                "select exists(select from public.training_transactions where source_split='live')"
            ).fetchone()[0]:
                parser.error("The performance source already contains live fixtures")
            conn.execute(
                """insert into public.training_transactions
                (merchant_id, masked_pan, transaction_date, amount, payment_channel,
                 transaction_status, merchant_category, source_split)
                select 'MER-' || (1000+mod(i,500)), 'synthetic',
                       date_trunc('day',timezone('Africa/Algiers', now()))
                         - interval '365 days'
                         + (mod(i,365) * interval '1 day')
                         + mod(i,2000) * interval '37 seconds',
                       case when mod(i,97)=0 then null else mod(i,100003)::numeric/100 end,
                       case when mod(i,5)=0 then 'Mobile App' else 'TPE / POS Terminal' end,
                       case when mod(i,11)=0 then 'Declined' else 'Accepted' end,
                       'Retail','live'
                from generate_series(1,%s) as n(i)""",
                (args.seed,),
            )
        return
    asyncio.run(benchmark(args, dsn, os.environ["API_TOKEN"]))


if __name__ == "__main__":
    main()
