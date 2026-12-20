"""Every SQL query the example app runs, one function each.

Handlers validate input and build responses; these talk to Postgres. Each
function takes `conn` and returns plain dicts, so handlers stay short and a
query used in several places is written once.

`conn` is either the app's Database, to run on its own, or the Connection
from `db.transaction()`, to run inside a transaction:

    async with self.db.transaction() as tx:
        current = await queries.lock_crew_members(tx, crew_id)
        await queries.remove_crew_members(tx, crew_id=crew_id, staff_ids=current - wanted)
        await queries.add_crew_members(tx, crew_id=crew_id, staff_ids=wanted - current)
"""


# Shipments


async def list_shipments(
    conn,
    q=None,
    status=None,
    max_weight=None,
    planet=None,
    crew_id=None,
    customer_id=None,
    sort=None,
    page=None,
    page_size=None,
):
    """Shipments matching every filter given; a filter left as None is off.
    With `page` and `page_size`, a page, sorted by `sort` (see
    Database.fetch_page); without, every match, as a list.
    """
    sql = """
        SELECT
            shipment.id,
            shipment.tracking,
            shipment.contents,
            shipment.weight_kg,
            shipment.status,
            shipment.customer_id,
            customer.name AS customer_name,
            shipment.destination_id,
            planet.name AS destination_name,
            shipment.crew_id,
            shipment.created_at,
            shipment.updated_at
        FROM shipment
        JOIN customer ON customer.id = shipment.customer_id
        JOIN planet ON planet.id = shipment.destination_id
        WHERE
            (
                %(q)s::text IS NULL
                OR shipment.contents ILIKE '%%' || %(q)s || '%%'
                OR customer.name ILIKE '%%' || %(q)s || '%%'
            )
            AND (%(status)s::text[] IS NULL OR shipment.status = ANY(%(status)s))
            AND (%(max_weight)s::float8 IS NULL OR shipment.weight_kg <= %(max_weight)s)
            AND (%(planet)s::text IS NULL OR planet.name ILIKE %(planet)s)
            AND (%(crew_id)s::bigint IS NULL OR shipment.crew_id = %(crew_id)s)
            AND (%(customer_id)s::bigint IS NULL OR shipment.customer_id = %(customer_id)s)
    """
    params = {
        "q": q,
        "status": status,
        "max_weight": max_weight,
        "planet": planet,
        "crew_id": crew_id,
        "customer_id": customer_id,
    }
    if page is None:
        return await conn.fetch_all(sql, params)

    return await conn.fetch_page(sql, params, page=page, page_size=page_size, sort=sort)


async def get_shipment(conn, shipment_id=None, tracking=None, customer_id=None):
    """One shipment by its id or its tracking number, or None. With a
    customer_id, only if it's that customer's.
    """
    # With neither, every filter would be off and this would return any
    # shipment at all.
    if (shipment_id is None) == (tracking is None):
        raise TypeError("Pass exactly one of shipment_id or tracking")

    sql = """
        SELECT *
        FROM shipment
        WHERE
            (%(id)s::bigint IS NULL OR id = %(id)s)
            AND (%(tracking)s::uuid IS NULL OR tracking = %(tracking)s)
            AND (%(customer_id)s::bigint IS NULL OR customer_id = %(customer_id)s)
    """
    params = {"id": shipment_id, "tracking": tracking, "customer_id": customer_id}
    return await conn.fetch_one(sql, params)


async def create_shipment(conn, data):
    """Insert a shipment and its first history entry, together. Returns its
    id.

    A bad customer, planet, or crew id is a foreign key violation.
    """
    async with conn.transaction() as tx:
        sql = """
            INSERT INTO shipment (
                customer_id,
                destination_id,
                crew_id,
                contents,
                weight_kg
            )
            VALUES (
                %(customer_id)s,
                %(destination_id)s,
                %(crew_id)s,
                %(contents)s,
                %(weight_kg)s
            )
            RETURNING id
        """
        shipment_id = await tx.fetch_value(sql, data)

        sql = """
            INSERT INTO shipment_history (shipment_id, status, note)
            VALUES (%(shipment_id)s, 'pending', 'Order received')
        """
        await tx.execute(sql, {"shipment_id": shipment_id})

    return shipment_id


async def update_shipment(conn, shipment_id, data):
    """Replace a shipment's writable columns. Its status changes only
    through add_shipment_history, so its history always explains it.

    A bad customer, planet, or crew id is a foreign key violation.
    """
    sql = """
        UPDATE shipment
        SET
            customer_id = %(customer_id)s,
            destination_id = %(destination_id)s,
            crew_id = %(crew_id)s,
            contents = %(contents)s,
            weight_kg = %(weight_kg)s
        WHERE id = %(id)s
    """
    await conn.execute(sql, {**data, "id": shipment_id})


async def list_shipment_history(conn, shipment_id):
    """A shipment's history, oldest first."""
    sql = """
        SELECT
            status,
            note,
            created_at
        FROM shipment_history
        WHERE shipment_id = %(shipment_id)s
        ORDER BY created_at, id
    """
    return await conn.fetch_all(sql, {"shipment_id": shipment_id})


async def add_shipment_history(conn, shipment_id, status, note):
    """Add an entry to a shipment's history and set its status to the
    entry's, together. Returns the entry.
    """
    async with conn.transaction() as tx:
        sql = """
            INSERT INTO shipment_history (shipment_id, status, note)
            VALUES (%(shipment_id)s, %(status)s, %(note)s)
            RETURNING status, note, created_at
        """
        params = {"shipment_id": shipment_id, "status": status, "note": note}
        entry = await tx.fetch_one(sql, params)

        sql = "UPDATE shipment SET status = %(status)s WHERE id = %(shipment_id)s"
        await tx.execute(sql, params)

    return entry


async def delete_shipment(conn, shipment_id):
    sql = "DELETE FROM shipment WHERE id = %(id)s"
    await conn.execute(sql, {"id": shipment_id})


# Planets and customers


async def list_planets(conn, ids=None, sort=None, page=None, page_size=None):
    """Planets, all or only these ids. With `page` and `page_size`, a page;
    without, every match, as a list.
    """
    sql = """
        SELECT
            id,
            name,
            sector,
            created_at,
            updated_at
        FROM planet
        WHERE (%(ids)s::bigint[] IS NULL OR id = ANY(%(ids)s))
    """
    params = {"ids": ids}
    if page is None:
        return await conn.fetch_all(sql, params)

    return await conn.fetch_page(sql, params, page=page, page_size=page_size, sort=sort)


async def get_planet(conn, planet_id):
    """One planet, or None."""
    planets = await list_planets(conn, ids=[planet_id])
    return planets[0] if planets else None


async def list_customers(conn, ids=None, planet=None, sort=None, page=None, page_size=None):
    """Customers with their home planet's name, matching every filter
    given. With `page` and `page_size`, a page; without, every match, as a
    list.
    """
    sql = """
        SELECT
            customer.id,
            customer.name,
            customer.planet_id,
            planet.name AS planet_name,
            customer.created_at,
            customer.updated_at
        FROM customer
        JOIN planet ON planet.id = customer.planet_id
        WHERE
            (%(ids)s::bigint[] IS NULL OR customer.id = ANY(%(ids)s))
            AND (%(planet)s::text IS NULL OR planet.name ILIKE %(planet)s)
    """
    params = {"ids": ids, "planet": planet}
    if page is None:
        return await conn.fetch_all(sql, params)

    return await conn.fetch_page(sql, params, page=page, page_size=page_size, sort=sort)


async def get_customer(conn, customer_id):
    """One customer, with their home planet's name, or None."""
    customers = await list_customers(conn, ids=[customer_id])
    return customers[0] if customers else None


# Staff and crews


async def list_staff(conn, ids=None, crew_eligible=None, sort=None, page=None, page_size=None):
    """Staff matching every filter given. With `page` and `page_size`, a
    page; without, every match, as a list.
    """
    sql = """
        SELECT
            id,
            name,
            title,
            crew_eligible,
            created_at,
            updated_at
        FROM staff
        WHERE
            (%(ids)s::bigint[] IS NULL OR id = ANY(%(ids)s))
            AND (%(crew_eligible)s::bool IS NULL OR crew_eligible = %(crew_eligible)s)
    """
    params = {"ids": ids, "crew_eligible": crew_eligible}
    if page is None:
        return await conn.fetch_all(sql, params)

    return await conn.fetch_page(sql, params, page=page, page_size=page_size, sort=sort)


async def get_staff(conn, staff_id):
    """One staff member, or None."""
    staff = await list_staff(conn, ids=[staff_id])
    return staff[0] if staff else None


async def list_crews(conn, ids=None, slug=None, sort=None, page=None, page_size=None):
    """Crews matching every filter given. With `page` and `page_size`, a
    page; without, every match, as a list.
    """
    sql = """
        SELECT
            id,
            slug,
            name,
            created_at,
            updated_at
        FROM crew
        WHERE
            (%(ids)s::bigint[] IS NULL OR id = ANY(%(ids)s))
            AND (%(slug)s::text IS NULL OR slug = %(slug)s)
    """
    params = {"ids": ids, "slug": slug}
    if page is None:
        return await conn.fetch_all(sql, params)

    return await conn.fetch_page(sql, params, page=page, page_size=page_size, sort=sort)


async def get_crew(conn, crew_id=None, slug=None):
    """One crew by its id or its slug, or None."""
    # With neither, every filter would be off and this would return any crew.
    if (crew_id is None) == (slug is None):
        raise TypeError("Pass exactly one of crew_id or slug")

    ids = None if crew_id is None else [crew_id]
    crews = await list_crews(conn, ids=ids, slug=slug)
    return crews[0] if crews else None


async def list_crew_members(conn, crew_ids=None, staff_ids=None):
    """Who's on which crew: (crew_id, staff_id) rows for these crews, or
    these staff members.
    """
    sql = """
        SELECT
            crew_id,
            staff_id
        FROM crew_member
        WHERE
            (%(crew_ids)s::bigint[] IS NULL OR crew_id = ANY(%(crew_ids)s))
            AND (%(staff_ids)s::bigint[] IS NULL OR staff_id = ANY(%(staff_ids)s))
    """
    return await conn.fetch_all(sql, {"crew_ids": crew_ids, "staff_ids": staff_ids})


async def count_shipments_by_crew(conn, crew_ids):
    """How many shipments each of these crews has: (crew_id, count) rows.
    A crew with none has no row.
    """
    sql = """
        SELECT
            crew_id,
            count(*) AS count
        FROM shipment
        WHERE crew_id = ANY(%(crew_ids)s)
        GROUP BY crew_id
    """
    return await conn.fetch_all(sql, {"crew_ids": crew_ids})


async def lock_crew_members(conn, crew_id):
    """Lock a crew for changing its members, and return their staff ids.

    Run it inside a transaction. Locks the crew row, not the member rows:
    FOR UPDATE only locks rows that exist, so it can't stop a new member
    being added, but every change to a crew's members takes this lock
    first, so they wait their turn. The ids are read after the lock, so
    they're current.
    """
    sql = "SELECT id FROM crew WHERE id = %(crew_id)s FOR UPDATE"
    await conn.execute(sql, {"crew_id": crew_id})

    sql = "SELECT staff_id FROM crew_member WHERE crew_id = %(crew_id)s"
    rows = await conn.fetch_all(sql, {"crew_id": crew_id})
    return {row.staff_id for row in rows}


async def remove_crew_members(conn, crew_id, staff_ids):
    """Take these staff members off a crew."""
    sql = """
        DELETE FROM crew_member
        WHERE
            crew_id = %(crew_id)s
            AND staff_id = ANY(%(staff_ids)s)
    """
    await conn.execute(sql, {"crew_id": crew_id, "staff_ids": list(staff_ids)})


async def add_crew_members(conn, crew_id, staff_ids):
    """Put these staff members on a crew. Someone already on it is a unique
    violation.
    """
    sql = """
        INSERT INTO crew_member (crew_id, staff_id)
        SELECT %(crew_id)s, unnest(%(staff_ids)s::bigint[])
    """
    await conn.execute(sql, {"crew_id": crew_id, "staff_ids": list(staff_ids)})


# Accounts

ACCOUNT_COLUMNS = """
    account.id,
    account.email,
    account.roles,
    account.is_active,
    account.last_login_at,
    staff.id AS staff_id,
    customer.id AS customer_id,
    account.created_at,
    account.updated_at
"""


async def get_account_by_token(conn, token_hash):
    """The account a live token belongs to, or None. Marks the token used.

    Includes the account's staff_id and customer_id, either of which can be
    None. Returns disabled accounts too, so the app can say why it refuses.
    """
    sql = f"""
        UPDATE api_token
        SET last_used_at = now()
        FROM account
        LEFT JOIN staff ON staff.account_id = account.id
        LEFT JOIN customer ON customer.account_id = account.id
        WHERE
            api_token.token_hash = %(token_hash)s
            AND api_token.revoked_at IS NULL
            AND (api_token.expires_at IS NULL OR api_token.expires_at > now())
            AND account.id = api_token.account_id
        RETURNING {ACCOUNT_COLUMNS}
    """
    return await conn.fetch_one(sql, {"token_hash": token_hash})


async def record_login(conn, account_id):
    """Mark an account as just signed in, and return it like
    get_account_by_token does.
    """
    # UPDATE can't LEFT JOIN its own table, so update in a CTE, then join.
    sql = f"""
        WITH account AS (
            UPDATE account
            SET last_login_at = now()
            WHERE id = %(id)s
            RETURNING *
        )
        SELECT {ACCOUNT_COLUMNS}
        FROM account
        LEFT JOIN staff ON staff.account_id = account.id
        LEFT JOIN customer ON customer.account_id = account.id
    """
    return await conn.fetch_one(sql, {"id": account_id})


async def get_password_hash(conn, email):
    """An account's id and password hash, or None. For checking a password
    only; never send this row to a client.

    Emails are stored lowercased, so this lowercases the one it's given.
    """
    sql = "SELECT id, password_hash FROM account WHERE email = lower(%(email)s)"
    return await conn.fetch_one(sql, {"email": email})


async def set_password_hash(conn, account_id, password_hash):
    sql = "UPDATE account SET password_hash = %(password_hash)s WHERE id = %(id)s"
    await conn.execute(sql, {"id": account_id, "password_hash": password_hash})


# API tokens


async def list_tokens(conn, account_id, ids=None, sort=None, page=None, page_size=None):
    """An account's live tokens, never the hashes. With `page` and
    `page_size`, a page; without, every match, as a list.
    """
    sql = """
        SELECT
            id,
            name,
            expires_at,
            last_used_at,
            created_at
        FROM api_token
        WHERE
            account_id = %(account_id)s
            AND revoked_at IS NULL
            AND (%(ids)s::bigint[] IS NULL OR id = ANY(%(ids)s))
    """
    params = {"account_id": account_id, "ids": ids}
    if page is None:
        return await conn.fetch_all(sql, params)

    return await conn.fetch_page(sql, params, page=page, page_size=page_size, sort=sort)


async def get_token(conn, account_id, token_id):
    """One of an account's live tokens, or None."""
    tokens = await list_tokens(conn, account_id=account_id, ids=[token_id])
    return tokens[0] if tokens else None


async def create_token(conn, account_id, name, token_hash, expires_at):
    sql = """
        INSERT INTO api_token (account_id, name, token_hash, expires_at)
        VALUES (%(account_id)s, %(name)s, %(token_hash)s, %(expires_at)s)
        RETURNING id, name, expires_at, created_at
    """
    params = {
        "account_id": account_id,
        "name": name,
        "token_hash": token_hash,
        "expires_at": expires_at,
    }
    return await conn.fetch_one(sql, params)


async def revoke_token(conn, account_id, token_id):
    """Revoke one of an account's tokens. Returns how many were revoked."""
    sql = """
        UPDATE api_token
        SET revoked_at = now()
        WHERE id = %(id)s AND account_id = %(account_id)s AND revoked_at IS NULL
    """
    return await conn.execute(sql, {"id": token_id, "account_id": account_id})
