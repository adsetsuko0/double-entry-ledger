"""HTTP cost of the API compared with the service layer.

Start the server first, with one worker, in another terminal:
  uv run uvicorn ledger.main:app --port 8000
Then:
  uv run python bench/api_bench.py [n=1000] [base_url=http://127.0.0.1:8000]

Phases (sequential, one keep-alive connection, n requests each, 100 warm-up first):
1. POST /v1/transfers, first execution (a -> b, amount 1, unique keys)
2. the same requests again (stored results)
3. GET /v1/accounts/{id}
4. GET with an invalid key (401 after one lookup)
Ends with a full reconciliation of the data created by the run.

WARNING: wipes the database from DATABASE_URL (local databases only).
"""

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable

import asyncpg
import httpx
from _common import DSN, assert_local_db, report, reset_database

from ledger.db.session import SessionFactory, engine
from ledger.security import generate_api_key, hash_api_key
from ledger.services.reconciliation import reconcile
from ledger.services.transfers import transfer

FUND = 10**12
WARMUP = 100


async def setup() -> tuple[str, int, int]:
    assert_local_db()
    api_key = generate_api_key()
    conn = await asyncpg.connect(DSN)
    try:
        await reset_database(conn)
        client_id = await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('api-bench', $1) RETURNING id",
            hash_api_key(api_key),
        )
        system_id = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency, allow_negative) "
            "VALUES (NULL, 'USD', true) RETURNING id"
        )
        a = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency) VALUES ($1, 'USD') RETURNING id", client_id
        )
        b = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency) VALUES ($1, 'USD') RETURNING id", client_id
        )
    finally:
        await conn.close()
    async with SessionFactory() as session:
        await transfer(
            session,
            client_id=client_id,
            idempotency_key="fund",
            from_account_id=system_id,
            to_account_id=a,
            amount=FUND,
        )
    return api_key, int(a), int(b)


async def main(n: int, base_url: str) -> None:
    api_key, a, b = await setup()
    auth = {"Authorization": f"Bearer {api_key}"}

    async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
        try:
            await client.get("/health")
        except httpx.HTTPError as exc:
            raise SystemExit(f"cannot reach {base_url}: start the server first ({exc})") from exc

        async def transfer_request(key: str) -> httpx.Response:
            return await client.post(
                "/v1/transfers",
                json={"from_account_id": a, "to_account_id": b, "amount": 1},
                headers={**auth, "Idempotency-Key": key},
            )

        async def phase(
            title: str, op: Callable[[int], Awaitable[httpx.Response]], expected: int
        ) -> None:
            for i in range(WARMUP):
                await op(-1 - i)

            print(f"{title}:")
            latencies: list[float] = []
            wrong = 0
            status_counts: dict[int, int] = {}
            first_unexpected: tuple[int, str] | None = None

            started = time.perf_counter()

            for i in range(n):
                t0 = time.perf_counter()
                response = await op(i)
                latencies.append(time.perf_counter() - t0)

                status_counts[response.status_code] = status_counts.get(response.status_code, 0) + 1

                if response.status_code != expected:
                    wrong += 1
                    if first_unexpected is None:
                        first_unexpected = (
                            response.status_code,
                            response.text[:500],
                        )

            report(n, time.perf_counter() - started, latencies)
            print(f"expected status: {expected}")
            print(f"actual statuses: {status_counts}")
            print(f"responses with an unexpected status: {wrong}")

            if first_unexpected is not None:
                status, body = first_unexpected
                print(f"first unexpected response: HTTP {status}")
                print(f"response body: {body}")

            print()

        await phase(
            "POST /v1/transfers (first execution)",
            lambda i: transfer_request(f"api-{i}"),
            201,
        )
        await phase(
            "POST /v1/transfers (stored results)",
            lambda i: transfer_request(f"api-{i}"),
            201,
        )
        await phase(
            "GET /v1/accounts/{id}",
            lambda i: client.get(f"/v1/accounts/{a}", headers=auth),
            200,
        )
        await phase(
            "GET with an invalid key",
            lambda i: client.get(f"/v1/accounts/{a}", headers={"Authorization": "Bearer lk_wrong"}),
            401,
        )

    async with SessionFactory() as session:
        final = await reconcile(session)
    print(f"reconciliation of the data created by the run: ok={final.ok}")
    await engine.dispose()


if __name__ == "__main__":
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    url = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000"
    asyncio.run(main(count, url))
