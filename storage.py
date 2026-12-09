"""Хранилище данных: Postgres (если задан DATABASE_URL) или память (для тестов)."""
import logging
import os
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

log = logging.getLogger("storage")

MSK = timezone(timedelta(hours=3))


def today_msk() -> date:
    return datetime.now(MSK).date()


class MemoryStorage:
    """Данные в памяти — пропадают при перезапуске. Только для тестов."""

    def __init__(self):
        self.users: dict[int, dict] = {}
        self.debts: dict[int, list] = defaultdict(list)
        self.budgets: dict[int, float] = {}
        self.usage: dict[tuple, int] = defaultdict(int)
        self._next_id = 1

    async def init(self):
        pass

    async def close(self):
        pass

    async def register_user(self, user_id: int, ref: int | None = None) -> bool:
        if user_id in self.users:
            return False
        self.users[user_id] = {"ref": ref, "first_seen": today_msk()}
        return True

    async def count_referrals(self, user_id: int) -> int:
        return sum(1 for u in self.users.values() if u["ref"] == user_id)

    async def get_debts(self, user_id: int) -> list[dict]:
        return [dict(d) for d in self.debts[user_id]]

    async def add_debt(self, user_id: int, name: str, balance: float, rate: float, min_payment: float):
        self.debts[user_id].append(
            {"id": self._next_id, "name": name, "balance": balance, "rate": rate, "min_payment": min_payment}
        )
        self._next_id += 1

    async def clear_debts(self, user_id: int):
        self.debts[user_id] = []

    async def get_budget(self, user_id: int) -> float | None:
        return self.budgets.get(user_id)

    async def set_budget(self, user_id: int, amount: float):
        self.budgets[user_id] = amount

    async def incr_usage(self, user_id: int) -> int:
        key = (user_id, today_msk())
        self.usage[key] += 1
        return self.usage[key]

    async def stats(self) -> dict:
        today = today_msk()
        return {
            "total": len(self.users),
            "new_today": sum(1 for u in self.users.values() if u["first_seen"] == today),
            "referred": sum(1 for u in self.users.values() if u["ref"]),
            "ai_today": sum(v for (uid, day), v in self.usage.items() if day == today),
        }


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id BIGINT PRIMARY KEY,
    ref BIGINT,
    first_seen DATE NOT NULL
);
CREATE TABLE IF NOT EXISTS debts (
    id SERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    name TEXT NOT NULL,
    balance DOUBLE PRECISION NOT NULL,
    rate DOUBLE PRECISION NOT NULL,
    min_payment DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS debts_user_idx ON debts (user_id);
CREATE TABLE IF NOT EXISTS budgets (
    user_id BIGINT PRIMARY KEY,
    amount DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS ai_usage (
    user_id BIGINT NOT NULL,
    day DATE NOT NULL,
    requests INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, day)
);
"""


class PostgresStorage:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.pool = None

    async def init(self):
        import asyncpg

        # statement_cache_size=0 нужен для пулеров соединений (pgbouncer в Neon/Supabase)
        self.pool = await asyncpg.create_pool(self.dsn, min_size=1, max_size=3, statement_cache_size=0)
        async with self.pool.acquire() as conn:
            await conn.execute(SCHEMA)
        log.info("Подключено к Postgres.")

    async def close(self):
        if self.pool:
            await self.pool.close()

    async def register_user(self, user_id: int, ref: int | None = None) -> bool:
        row = await self.pool.fetchval(
            "INSERT INTO users (user_id, ref, first_seen) VALUES ($1, $2, $3) "
            "ON CONFLICT (user_id) DO NOTHING RETURNING user_id",
            user_id, ref, today_msk(),
        )
        return row is not None

    async def count_referrals(self, user_id: int) -> int:
        return await self.pool.fetchval("SELECT count(*) FROM users WHERE ref = $1", user_id)

    async def get_debts(self, user_id: int) -> list[dict]:
        rows = await self.pool.fetch(
            "SELECT id, name, balance, rate, min_payment FROM debts WHERE user_id = $1 ORDER BY id", user_id
        )
        return [dict(r) for r in rows]

    async def add_debt(self, user_id: int, name: str, balance: float, rate: float, min_payment: float):
        await self.pool.execute(
            "INSERT INTO debts (user_id, name, balance, rate, min_payment) VALUES ($1, $2, $3, $4, $5)",
            user_id, name, balance, rate, min_payment,
        )

    async def clear_debts(self, user_id: int):
        await self.pool.execute("DELETE FROM debts WHERE user_id = $1", user_id)

    async def get_budget(self, user_id: int) -> float | None:
        return await self.pool.fetchval("SELECT amount FROM budgets WHERE user_id = $1", user_id)

    async def set_budget(self, user_id: int, amount: float):
        await self.pool.execute(
            "INSERT INTO budgets (user_id, amount) VALUES ($1, $2) "
            "ON CONFLICT (user_id) DO UPDATE SET amount = EXCLUDED.amount",
            user_id, amount,
        )

    async def incr_usage(self, user_id: int) -> int:
        return await self.pool.fetchval(
            "INSERT INTO ai_usage (user_id, day, requests) VALUES ($1, $2, 1) "
            "ON CONFLICT (user_id, day) DO UPDATE SET requests = ai_usage.requests + 1 "
            "RETURNING requests",
            user_id, today_msk(),
        )

    async def stats(self) -> dict:
        today = today_msk()
        return {
            "total": await self.pool.fetchval("SELECT count(*) FROM users"),
            "new_today": await self.pool.fetchval("SELECT count(*) FROM users WHERE first_seen = $1", today),
            "referred": await self.pool.fetchval("SELECT count(*) FROM users WHERE ref IS NOT NULL"),
            "ai_today": await self.pool.fetchval(
                "SELECT coalesce(sum(requests), 0) FROM ai_usage WHERE day = $1", today
            ),
        }


def create_storage():
    dsn = os.getenv("DATABASE_URL")
    if dsn:
        return PostgresStorage(dsn)
    log.warning("DATABASE_URL не задан: данные хранятся в памяти и пропадут при перезапуске!")
    return MemoryStorage()
