import asyncio

from sqlalchemy import text

from ledger.db.session import engine


async def main():
    async with engine.connect() as conn:
        result = await conn.execute(
            text("""
                SELECT id, name
                FROM api_clients
                ORDER BY id
            """)
        )
        print(result.mappings().all())

    await engine.dispose()


asyncio.run(main())
