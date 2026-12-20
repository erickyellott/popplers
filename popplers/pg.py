"""Postgres: a connection pool and a few query helpers. Raw SQL in, rows out.

Layered on the core, and the first piece with a dependency: psycopg 3 and its
pool (`psycopg[binary,pool]`). Import it explicitly with `import popplers.pg`.

Queries use psycopg's named parameters, `%(name)s`, so a dict from a schema
can be passed straight in. Rows come back as AttrDicts: dicts whose
columns can also be read as attributes.
"""

import contextlib
import re

import psycopg
import psycopg.rows
import psycopg.sql
import psycopg_pool

from popplers.datastructures import AttrDict
from popplers.errors import HTTPError


class Database:
    """A pool of Postgres connections, with helpers for one-off queries.

    Open it in `App.startup` and close it in `App.shutdown`. Each helper
    borrows a connection for one query and commits it. For several queries
    that must succeed or fail together, use `transaction()`. `pool` is the
    underlying psycopg pool, for anything the helpers don't cover.

    By default `open()` doesn't wait for Postgres: the server starts even if
    the database is down, and the pool keeps reconnecting in the background.
    Pair it with a readiness check that calls `ping()`. Pass `wait=True` to
    fail startup instead. A query waits up to `timeout` seconds for a free
    connection, then raises PoolTimeout, which `http_error` makes a 503.

    Example:

        class PlanetExpressApp(App):
            db = None

            async def startup(self):
                self.db = Database(url="postgresql://localhost/popplers")
                await self.db.open()

            async def shutdown(self):
                if self.db:
                    await self.db.close()

        # in a rest.JSONHandler
        sql = "SELECT * FROM shipment WHERE id = %(id)s"
        shipment = await self.db.fetch_one(sql, {"id": 42})
    """

    def __init__(self, url, min_size=1, max_size=10, timeout=10, wait=False):
        self.wait = wait
        self.pool = psycopg_pool.AsyncConnectionPool(
            conninfo=url,
            min_size=min_size,
            max_size=max_size,
            timeout=timeout,
            # Check each connection as it's handed out, so one that died (a
            # database restart, a failover) is replaced instead of failing the
            # query that got it.
            check=psycopg_pool.AsyncConnectionPool.check_connection,
            kwargs={"row_factory": psycopg.rows.class_row(AttrDict)},
            open=False,
        )

    async def open(self):
        """Open the pool. With wait=True, wait until its first connections
        are ready, and raise if they aren't.
        """
        await self.pool.open(wait=self.wait)

    async def close(self):
        await self.pool.close()

    async def ping(self, timeout=1):
        """Whether Postgres answers within `timeout` seconds. For readiness
        checks, which k8s gives 1 second by default.
        """
        try:
            async with self.pool.connection(timeout=timeout) as raw:
                await raw.execute("SELECT 1")
        except (psycopg.Error, psycopg_pool.PoolTimeout):
            return False

        return True

    def dump(self, sql, params=None):
        """The query with its parameters filled in, for debugging.

        For reading only: psycopg sends parameters separately from the SQL,
        so this isn't what Postgres receives, and it shouldn't be run.

        Example:

            sql = "SELECT * FROM shipment WHERE recipient = %(recipient)s"
            logger.debug(self.db.dump(sql, {"recipient": "Lrrr"}))
            # SELECT * FROM shipment WHERE recipient = 'Lrrr'
        """
        return render_query(sql, params)

    async def fetch_all(self, sql, params=None):
        """Every row, as a list of dicts."""
        async with self.connection() as conn:
            return await conn.fetch_all(sql, params)

    async def fetch_one(self, sql, params=None):
        """The first row, or None."""
        async with self.connection() as conn:
            return await conn.fetch_one(sql, params)

    async def fetch_value(self, sql, params=None):
        """The first column of the first row, or None."""
        async with self.connection() as conn:
            return await conn.fetch_value(sql, params)

    async def execute(self, sql, params=None):
        """Run a statement and return how many rows it affected."""
        async with self.connection() as conn:
            return await conn.execute(sql, params)

    async def fetch_page(self, sql, params, page, page_size, sort=None, tiebreaker="id DESC"):
        """One page of a query, with the totals to page through it.

        See Connection.fetch_page.
        """
        async with self.connection() as conn:
            return await conn.fetch_page(
                sql,
                params,
                page=page,
                page_size=page_size,
                sort=sort,
                tiebreaker=tiebreaker,
            )

    @contextlib.asynccontextmanager
    async def transaction(self):
        """Run several queries on one connection, in one transaction.

        Commits when the block ends, and rolls back if it raises.

        Example:

            async with self.db.transaction() as tx:
                await tx.execute("UPDATE shipment SET ...", data)
                await tx.execute("INSERT INTO shipment_event ...", event)
        """
        async with self.pool.connection() as raw:
            async with raw.transaction():
                yield Connection(raw)

    @contextlib.asynccontextmanager
    async def connection(self):
        """Borrow a connection for one or more queries.

        The pool commits when the block ends, and rolls back if it raises.
        """
        async with self.pool.connection() as raw:
            yield Connection(raw)


class Connection:
    """One borrowed connection, with the same helpers as Database.

    `db.transaction()` hands you one. Since it has the same methods as
    Database, a function written against those works with either: pass the
    Database to run on its own, or a Connection to join a transaction.

    Example:

        async with self.db.transaction() as tx:
            current = await queries.lock_crew_members(tx, crew_id)
            await queries.remove_crew_members(tx, crew_id=crew_id, staff_ids=current - wanted)
            await queries.add_crew_members(tx, crew_id=crew_id, staff_ids=wanted - current)
    """

    def __init__(self, raw):
        self.raw = raw

    @contextlib.asynccontextmanager
    async def transaction(self):
        """A transaction inside this one: a savepoint.

        If the block raises, only its own changes roll back. Lets a function
        that opens a transaction run inside a caller's.
        """
        async with self.raw.transaction():
            yield self

    async def fetch_all(self, sql, params=None):
        cursor = await self.raw.execute(sql, params)
        return await cursor.fetchall()

    async def fetch_one(self, sql, params=None):
        cursor = await self.raw.execute(sql, params)
        return await cursor.fetchone()

    async def fetch_value(self, sql, params=None):
        row = await self.fetch_one(sql, params)
        if not row:
            return None

        return next(iter(row.values()))

    async def execute(self, sql, params=None):
        cursor = await self.raw.execute(sql, params)
        return cursor.rowcount

    async def fetch_page(self, sql, params, page, page_size, sort=None, tiebreaker="id DESC"):
        """One page of a query, with the totals to page through it.

        Takes your query without ORDER BY or LIMIT, and its params. Sorts by
        `sort`, a list of column names each optionally prefixed with `-` for
        descending, then `tiebreaker`, so rows that tie stay in a stable
        order. Sort keys must be columns your query returns, from an
        allowlist, as a ListSchema's are. `page` counts from 1.

        Example:

            sql = "SELECT * FROM shipment WHERE status = ANY(%(status)s)"
            page = await self.db.fetch_page(
                sql,
                {"status": ["lost"]},
                page=2,
                page_size=100,
                sort=["-weight_kg"],
            )
            # {"items": [...], "page": 2, "page_size": 100,
            #  "total_items": 500, "total_pages": 5}
        """
        order_by = ", ".join([*sort_terms(sort or []), tiebreaker])
        page_sql = f"""
            SELECT * FROM ({sql}) AS rows
            ORDER BY {order_by}
            LIMIT %(page_size)s OFFSET (%(page)s - 1) * %(page_size)s
        """
        count_sql = f"SELECT count(*) FROM ({sql}) AS rows"

        page_params = {**params, "page": page, "page_size": page_size}
        items = await self.fetch_all(page_sql, page_params)
        total_items = await self.fetch_value(count_sql, params)

        return {
            "items": items,
            "page": page,
            "page_size": page_size,
            "total_items": total_items,
            "total_pages": -(-total_items // page_size),  # rounds up
        }




# A column name, optionally prefixed with - for descending.
SORT_KEY_REGEX = re.compile(r"-?[A-Za-z_][A-Za-z0-9_]*")


def sort_terms(sort):
    """["-weight_kg", "recipient"] -> ["weight_kg DESC", "recipient ASC"].

    The keys go into the SQL, so they must come from an allowlist, as
    ListSchema's are. Anything that isn't a plain column name raises.
    """
    terms = []
    for key in sort:
        if not SORT_KEY_REGEX.fullmatch(key):
            raise ValueError(f"Not a column name: {key!r}")

        direction = "DESC" if key.startswith("-") else "ASC"
        terms.append(f"{key.removeprefix('-')} {direction}")

    return terms

# %(name)s, %s, or %% (a literal percent sign).
PLACEHOLDER_REGEX = re.compile(r"%\((\w+)\)s|%s|%%")


def render_query(sql, params):
    """Replace each placeholder in `sql` with its value as a SQL literal."""
    if params is None:
        return sql

    positional = iter(params) if not isinstance(params, dict) else None

    def literal(match):
        if match.group(0) == "%%":
            return "%"

        value = params[match.group(1)] if match.group(1) else next(positional)
        return psycopg.sql.Literal(value).as_string(None)

    return PLACEHOLDER_REGEX.sub(literal, sql)

def http_error(exc):
    """Turn a Postgres error into an HTTPError, or None.

    A unique violation is a 409; a foreign key, not-null, or check violation
    is a 422; no connection within the pool's timeout is a 503. The error
    code is Postgres's name for the condition, the developer message names
    the constraint, the user message is friendly, and the debug message is
    Postgres's own text, which includes the values involved ("Key
    (email)=(...) already exists"). Call it from `App.handle_exception` to
    opt in.

    Example:

        def handle_exception(self, request, exc):
            if error := popplers.pg.http_error(exc):
                return self.handle_error(request, error)
            return super().handle_exception(request, exc)
    """
    match exc:
        case psycopg_pool.PoolTimeout():
            return HTTPError(
                status_code=503,
                developer_message="Database unavailable",
                user_message="We're having trouble right now. Try again shortly.",
                debug_message=f"No connection within the pool timeout: {exc}",
                error_code="DATABASE_UNAVAILABLE",
            )
        case psycopg.errors.UniqueViolation():
            status_code, error_code = 409, "UNIQUE_VIOLATION"
            developer_message = "Unique constraint {} violated"
            user_message = "That already exists."
        case psycopg.errors.ForeignKeyViolation():
            status_code, error_code = 422, "FOREIGN_KEY_VIOLATION"
            developer_message = "Foreign key constraint {} violated"
            user_message = "Something this refers to doesn't exist."
        case psycopg.errors.NotNullViolation():
            status_code, error_code = 422, "NOT_NULL_VIOLATION"
            developer_message = "Not-null constraint on column {} violated"
            user_message = "Something required is missing."
        case psycopg.errors.CheckViolation():
            status_code, error_code = 422, "CHECK_VIOLATION"
            developer_message = "Check constraint {} violated"
            user_message = "That isn't allowed."
        case _:
            return None

    # The developer message names the constraint, which any client may see.
    # The debug message is Postgres's own text, including the values involved:
    # 'duplicate key value violates unique constraint "crew_member_pkey". Key
    # (crew_id, staff_id)=(1, 2) already exists.'
    name = exc.diag.constraint_name or exc.diag.column_name or "?"
    parts = [exc.diag.message_primary, exc.diag.message_detail]

    return HTTPError(
        status_code=status_code,
        developer_message=developer_message.format(f'"{name}"'),
        user_message=user_message,
        debug_message=". ".join(part.rstrip(".") for part in parts if part) + ".",
        error_code=error_code,
    )
