# popplers

An ASGI web framework for JSON APIs, written from scratch in Python. This is a
**learning project** — the goal is understanding internals, not shipping fast.

## How to work on this

- Explain the _why_ behind a design before writing code for it. Prefer a
  concrete example or a pointer to real source (Starlette, Django, Tornado) over
  a finished implementation.
- Work in small steps and stop for review. Don't batch phases together, and
  don't implement ahead of what's being discussed.
- Speed is not the priority. Understanding is.
- When a decision has a real trade-off, name the alternatives and recommend one.
  Don't quietly pick.

## Design principles

These are the tiebreakers. When a decision is close, these decide it.

1. **No magic.** Nothing inspects a function signature to decide what runs. No
   dependency injection. If you can't read a class and know what it does, it's
   wrong.
2. **Explicit over implicit.** Handlers take a request and _return_ a response.
   No hidden mutation of `self` to produce output.
3. **Small core, big userland.** The framework owns HTTP and nothing else.
4. **ASGI-native.** No WSGI compatibility shims, ever.
5. **Streaming is not a special case.** Buffered is the one-chunk stream.
6. **No mandatory dependencies.** Never add an import to the core without asking
   first. Pydantic, Redis, and JWT libraries are opt-in, never welded in.

## Out of scope

Saying no now prevents cruft later. Don't build these, and don't design around
the possibility of them:

- ORM, migrations, templates, static file serving, admin site (migrations
  will live in a separate sibling package). The one exception: Jinja2
  templates for the built-in browsable API's own pages, not for apps.
- Dependency injection
- Sync handler support (async only — no threadpool fallback)

## Reference points

Tornado's class-based handlers with verb methods are the closest shape. Django's
ergonomics are the target; Django's accumulated cruft is not. FastAPI is an
anti-reference — its dependency injection is too magical, it makes you declare
the same type repeatedly, and Pydantic is a hard dependency.

## Current state

`SPEC.md` shows the user-facing API by example, with open questions marked
**OPEN**. Keep it in sync when a decision changes what user code looks like.
`popplers/` implements it; `example/` is a small app written against it.

## Commands

- Benchmarks: `PYTHONPATH=. python3 bench/run.py` compares against the latest
  saved run; add `--save --label "..."` to save one in `bench/results/`.
- Framework comparison, in-process: `PYTHONPATH=. uv run --with starlette
  --with fastapi --with django --with tornado bench/compare.py`
- Framework comparison over HTTP (needs `oha`): same, plus
  `--with "uvicorn[standard]" --with granian`, running `bench/load.py`

## Layout

- `popplers/core.py` — `App`, `Handler`, `Request`, `Response`
- `popplers/rest.py` — `JSONApp`, `JSONHandler` (`query_schema`,
  `body_schema`, `response_schema`, read by `query()`, `body()`,
  `respond()`), layered on the core
- `popplers/validation.py` — fields (`StrField`, `IntField`, ..., also the
  route types) and schemas (`Schema`, `QueryParamSchema`, `ListSchema`,
  `PageSchema`); validate input, `dump` output, `json_schema` for docs
- `popplers/pg.py` — Postgres pool and query helpers (psycopg 3), layered;
  needs psycopg
- `popplers/browsable.py` — HTML pages for JSON responses in a browser,
  forms from declared schemas, `RootHandler`; layered, needs Jinja2.
  Templates in `popplers/templates/`
- `popplers/auth.py` — bearer tokens, Basic credentials, scrypt passwords,
  `Role`, `Policy`, `has_permission`, and `Account`, a minimal contract
  (`id`, `email`, `roles`, `is_active`); no tables, apps load accounts,
  subclass `Account`, and own row scoping
- `popplers/argon2.py` — argon2id passwords, matching `auth`'s scrypt
  functions, plus `needs_rehash`; layered, needs argon2-cffi
- `popplers/routing.py` — pattern parsing, types, regex safety, lookup
- `popplers/datastructures.py` — `AttrDict` (database rows, path params),
  query params, headers, cookies
- `popplers/errors.py` — `HTTPError`, `ValidationError`, `ClientDisconnect`

## Conventions

- Python 3.14+ only. Use current syntax (`match`, unparenthesized
  `except A, B:`) freely.
- Prefer keyword arguments at call sites: `Router(routes=routes)`. A call
  with one obvious argument can pass it positionally: `Response(body)`.
- Don't nest constructor calls in examples. Assign each piece to a variable
  on its own line: `router = Router(routes=routes)`, then
  `app = App(router=router)`.
- A `Policy` is always fully expanded, one item per line, even with a
  single item: each `Role(...)` with `name=` and `permissions=` on their
  own lines, and each permission on its own line. A handler's
  `permissions` is always a list, even of one: `["shipment.read"]`.
- One handler class per endpoint (path and verb), named resource, action,
  `Handler`: `ShipmentListHandler`, `ShipmentCreateHandler`,
  `ShipmentRetrieveHandler`, `ShipmentUpdateHandler`,
  `ShipmentDeleteHandler`.
- A handler declares its schemas as attributes, like `permissions`:
  `query_schema`, `body_schema`, `response_schema`. A one-off schema is a
  class declared in the handler (`class BodySchema(...)`) and then assigned
  (`body_schema = BodySchema`); a shared one is just assigned. In a handler,
  nested classes come first, then one block of attributes (`permissions`, then
  the schemas), then methods: Python can't name a class before it's defined. A
  schema instance is a field (`customer = CustomerSchema()`,
  `ListField(CrewSchema())`); there's no NestedField. Nest a child schema
  class inside the schema that uses it (`StaffSchema.CrewSchema`). Every
  schema class has a `Schema` suffix. One output schema per resource, the same
  in a list and on its own; a list that sends less uses `exclude` on its
  `PageSchema`. Never a second "summary" or "list item" schema. A related
  collection that can grow, like a shipment's history, gets its own endpoint
  instead of being embedded.
- A resource's handlers all inherit `Base<Resource>Handler`, with
  `get_object(request)` (or a 404), `list_objects(request, params)`, and,
  when it sends related objects, `add_related(rows)`, called explicitly by
  the handlers that send them. `get_<resource>` is built on
  `list_<resource>s(ids=[...])`, so a resource's columns live in one query.
- Updates are PUT with every writable field; the example has no PATCH. A
  change with side effects, like a shipment's status, gets its own
  endpoint (`POST /shipments/:id/history`) instead of a PUT field.
- Name things for what they are, not generically: `shipment_history`, not
  `event`.
- The route table is `(path, method, handler)`, in one place, grouped by
  resource with blank lines, its columns padded to line up.
- Separate logical blocks inside a function with a blank line: guard
  clauses, a loop, the final return. Exception: no blank line between
  fetching the data and returning it in a response.
- Table names are singular: `shipment`, `crew_member`, not `shipments`.
- No table aliases in SQL: write `shipment.id`, `customer.name`, not `s.id`.
  Column aliases for output names are fine (`customer.name AS customer_name`).
- Format SQL with 4 spaces per nesting level, not aligned to the line above:
  one column per line under `SELECT`, conditions under `WHERE` each starting
  with `AND`/`OR`, and an opening paren at the end of a line with its contents
  indented one level and the closing paren back at the outer level.
- In an app, SQL lives in a `queries.py` of plain async functions, one per
  query, each taking `conn`: the Database, or a `tx` from `db.transaction()`
  to join a transaction. Handlers validate, call them, and build responses.
- Put SQL in its own `sql` variable, then pass it to the query helper:
  `sql = "SELECT ..."` then `await self.db.fetch_one(sql, params)`.
- Related objects: keep the `_id` column and add the object. Load it with
  small queries, one per relation for all the rows being sent (`WHERE id =
  ANY(%(ids)s)`), never one per row, and never by building JSON in SQL.
- Optional filters: one fixed query, each filter `(%(x)s::type IS NULL OR
  condition)`, schema fields `default=None`. No query building.
- One query function per resource read, `list_<resource>s(conn, <filters>,
  ids=None, sort=None, page=None, page_size=None)`, with explicit keyword
  arguments, never a params bag. With `page` it returns
  `conn.fetch_page(...)`; without, `conn.fetch_all(...)`. Handlers call it
  as `list_x(self.db, **params)`. A single row is `get_<resource>`, by id
  or another unique key (`get_shipment(tracking=...)`), guarding that
  exactly one is given.
- Sentence case for every message: errors, log lines, validation messages
  ("Shipment not found", "Must be a number"). Two exceptions: a leading code
  name stays as written ("body() already read the body"), and HTTP status
  phrases stay as Python has them ("Not Found").
- Docstrings: one short summary line, a blank line, a longer description if
  needed, then an `Example:` block if useful. Document public classes
  (`App`, `Handler`, `Request`, `Response`, ...) thoroughly.
- Order code top-down: a caller comes before the functions it calls, like
  `handle_http` before `handle_request`. Small building-block classes can
  stay at the top of a module.
- Put a module constant, schema, or helper directly above the first class or
  function that uses it.
- No `_private` methods or functions unless something really needs hiding.
  Internal state attributes (`_body`, `_pairs`) are fine.
- For non-stdlib imports, `import popplers` and use `popplers.Response`. No
  `from popplers import ...`, no aliases.

<!-- ## More conventions
     Fill in as they get decided: error response schema, module boundaries,
     naming. These are the "we already argued about this" notes. -->
