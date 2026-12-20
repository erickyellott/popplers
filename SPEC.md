# popplers by example

The spec for popplers, written as the code you'd write against it. Each section
defines an app, or part of one, and walks through the permutations of one
concept. Request blocks state the expected behavior and can become a test
suite later.

Sections marked **OPEN** have unresolved decisions; their code is a sketch.

## 1. Hello world

The smallest complete app: one handler, one route, one app.

```python
import popplers


class HelloHandler(popplers.Handler):
    async def get(self, request):
        return popplers.Response("Good news, everyone!\n")


router = popplers.Router(routes=[("/", "GET", HelloHandler)])
app = popplers.App(router=router)
```

```
GET /      -> 200 "Good news, everyone!\n"
HEAD /     -> 200, no body
POST /     -> 405, Allow: GET, HEAD
GET /nope  -> 404
```

## 2. Handlers

One class per endpoint: a path and a verb. Its async method is named after
the verb it's routed to, `get`, `post`, `put`, `patch`, `delete`, `head`, or
`options`, and takes the request and returns a `Response`. The request is
also on `self.request`, for helper methods, and the app is on `self.app`,
for shared resources.

Name a handler after its resource and action, with a `Handler` suffix:
`ShipmentListHandler`, `ShipmentCreateHandler`, `ShipmentRetrieveHandler`,
`ShipmentUpdateHandler`, `ShipmentDeleteHandler`. Code the handlers for
one object share, like loading it, goes on a base class, called only where
it's needed.

```python
SHIPMENTS = {}


class ShipmentListHandler(popplers.Handler):
    async def get(self, request):
        return popplers.Response(str(list(SHIPMENTS.values())))


class ShipmentCreateHandler(popplers.Handler):
    async def post(self, request):
        shipment_id = len(SHIPMENTS) + 1
        SHIPMENTS[shipment_id] = (await request.body()).decode()
        return popplers.Response(
            body=SHIPMENTS[shipment_id],
            status_code=201,
            headers={"location": f"/shipments/{shipment_id}"},
        )


class BaseShipmentHandler(popplers.Handler):
    def get_object(self, request):
        shipment_id = request.path_params.id
        if shipment_id not in SHIPMENTS:
            raise popplers.HTTPError(status_code=404, developer_message="Shipment not found")
        return SHIPMENTS[shipment_id]


class ShipmentRetrieveHandler(BaseShipmentHandler):
    async def get(self, request):
        return popplers.Response(self.get_object(request))


class ShipmentDeleteHandler(BaseShipmentHandler):
    async def delete(self, request):
        self.get_object(request)
        SHIPMENTS.pop(request.path_params.id)
        return popplers.Response(status_code=204)
```

```
POST /shipments "Slurm, 500 cans"   -> 201, Location: /shipments/1
GET /shipments/1                    -> 200 "Slurm, 500 cans"
DELETE /shipments/1                 -> 204
GET /shipments/1                    -> 404
POST /shipments/1                   -> 405, Allow: GET, HEAD, DELETE
FOO /shipments                      -> 501
```

Verbs come from a fixed allowlist: `GET`, `HEAD`, `POST`, `PUT`, `PATCH`,
`DELETE`, `OPTIONS`. A method outside it is a 501 and never reaches a
handler. A listed method with no handler on that path is a 405, whose
`Allow` header lists the ones that have one. HEAD runs the GET handler,
without a body, unless HEAD has its own.

### Hooks

`before` runs after routing and right before the verb method. `after` runs
once the verb method returns, before the response is sent. Both are optional.

```python
class ShipmentRetrieveHandler(BaseShipmentHandler):
    async def before(self, request):
        if request.path_params.id not in SHIPMENTS:
            return popplers.Response(body="shipment not found\n", status_code=404)
        return None  # continue to the verb method

    async def after(self, request, response):
        response.headers.set("x-shipment-id", str(request.path_params.id))
        return response
```

```
GET /shipments/1     -> before, then get, then after
GET /shipments/999   -> before returns 404; get and after don't run
POST /shipments/1    -> 405; no handler, so no hooks run
```

- `before` returns `None` to continue, or a `Response` to stop early.
- `after` returns the response to send, either the one it was given or a
  replacement.
- Override in a subclass and call `await super().before(request)` to keep the
  parent's behavior.

## 3. Routing

A route table is a list of `(path, method, handler)` entries. A `Router`
holds the table, and the `App` takes the router. That's the only
registration. Keep the whole table in one place, grouped by resource with
blank lines and its columns lined up, so every endpoint can be read at a
glance:

```python
# app.py
import popplers

import shipping

routes = [
    ("/shipments",             "GET",    shipping.ShipmentListHandler),
    ("/shipments",             "POST",   shipping.ShipmentCreateHandler),
    ("/shipments/:id(int)",    "GET",    shipping.ShipmentRetrieveHandler),
    ("/shipments/:id(int)",    "PUT",    shipping.ShipmentUpdateHandler),
    ("/shipments/:id(int)",    "DELETE", shipping.ShipmentDeleteHandler),

    ("/track/:tracking(uuid)", "GET",    shipping.ShipmentTrackingHandler),
]

router = popplers.Router(routes=routes)
app = popplers.App(router=router)
```

### Params

`:name` captures one path segment as a string. `:name(...)` constrains it:
if the parentheses hold a type name, it's that type; anything else is a
regex.

```python
("/planets/:name", "GET", PlanetRetrieveHandler)                         # str
("/shipments/:id(int)", "GET", ShipmentRetrieveHandler)                  # type
(r"/manifests/:year(\d{4})/:month(\d{2})", "GET", ManifestRetrieveHandler)  # regex, str
("/labels/:tracking(uuid)/:rest(path)", "GET", LabelRetrieveHandler)     # path is last
```

Built-in types:

| Type    | Matches                         | Value       |
| ------- | ------------------------------- | ----------- |
| `str`   | one segment (the default)       | `str`       |
| `int`   | a whole number, 1 or more       | `int`       |
| `float` | a decimal number                | `float`     |
| `slug`  | letters, digits, `-`, `_`       | `str`       |
| `uuid`  | `8-4-4-4-12` hex                | `uuid.UUID` |
| `path`  | the rest of the URL, with `/`   | `str`       |

Each built-in type is a field from `popplers.validation`: `int` is a
`PositiveIntField`, `uuid` a `UUIDField`, and so on.

```
GET /shipments/2           -> ShipmentRetrieveHandler, path_params {"id": 2}
GET /shipments/abc         -> 404 (not an int)
GET /manifests/3000/01      -> path_params {"year": "3000", "month": "01"}
GET /labels/<uuid>/a/b.pdf  -> path_params {"tracking": UUID(...), "rest": "a/b.pdf"}
```

When a static path and a param path could both match, the static one wins,
whatever order they're listed in:

```python
("/planets/:name", "GET", PlanetRetrieveHandler)
("/planets/earth", "GET", EarthRetrieveHandler)
```

```
GET /planets/earth          -> EarthRetrieveHandler
GET /planets/mars           -> PlanetRetrieveHandler, path_params {"name": "mars"}
```

### Custom types

A route type is any object with a `parse(segment)` method that returns the
value, or raises `ValueError` when the segment doesn't match. Pass your own to
the `Router` by name. They're added to the built-ins, and win if a name
clashes.

```python
class PlanetType:
    def parse(self, segment):
        if segment not in ("earth", "mars", "omicron-persei-8"):
            raise ValueError(segment)
        return segment


routes = [("/planets/:name(planet)", "GET", PlanetRetrieveHandler)]
types = {"planet": PlanetType()}
router = popplers.Router(routes=routes, types=types)
```

```
GET /planets/mars           -> PlanetRetrieveHandler, path_params {"name": "mars"}
GET /planets/pluto          -> 404 (no route matches)
```

### Startup errors

Each of these raises when the `Router` is constructed:

- `("shipments", ...)` (no leading slash)
- `(r"/shipments/:id(\d+[)", ...)` (invalid regex)
- `("/a/:x/:x", ...)` (repeated param)
- `("/labels/:rest(path)/edit", ...)` (`path` not last)
- `("/shipments", "FETCH", ...)` (not a known method)
- `("/shipments", "POST", ShipmentListHandler)` (the handler has no `post`)
- the same path and method twice

## 4. Requests

Every verb method receives the request. Everything except the body is
available immediately; the body is async because it's still arriving on the
socket.

```python
class ShipmentListHandler(popplers.Handler):
    async def get(self, request):
        request.method                       # "GET"
        request.path                         # "/shipments"
        request.path_params                  # {}; request.path_params.id on /shipments/:id
        request.query_params.get("page")     # "2", or None
        request.query_params.getlist("status")  # ["pending", "lost"]
        request.query_string                 # b"page=2&status=pending,lost"
        request.headers.get("content-type")  # case-insensitive
        request.headers.getlist("accept")    # every value
        request.cookies.get("session")
        request.client                       # ("10.0.0.5", 51234)
        request.http_version                 # "1.1"
        request.url                          # "https://planetexpress.earth/shipments?page=2"
        request.scheme                       # "https"
        request.host                         # "planetexpress.earth"
```

### Query params

`request.query_params` is read-only. Values are always strings. There are two
ways to read it: `get` for one value, `getlist` for many. There's no `[]`
access.

```python
# GET /shipments?page=2&status=pending,in_transit&status=lost&q=Kroker,+Kif

q = request.query_params

q.get("page")                    # "2"
q.get("limit")                   # None
q.get("limit", "20")             # "20"
q.get("limit", required=True)    # 400: Missing query param 'limit'
q.get("q")                       # "Kroker, Kif"

q.getlist("status")              # ["pending", "in_transit", "lost"]
q.getlist("crew")                # []
q.getlist("crew", required=True) # 400: Missing query param 'crew'
```

`get` returns the value exactly as sent, with no splitting or stripping. If a
key repeats, `get` returns the first value.

```
?page=2&page=3   q.get("page") -> "2"
?q=              q.get("q")    -> ""
?flag            q.get("flag") -> ""
```

`getlist` splits on commas, flattens repeated keys, strips whitespace from
each item, and drops empty items. Turn splitting or stripping off per call.
Spaces in these URLs are shown decoded; on the wire they're `+` or `%20`.

```
?ids=1,2,3         q.getlist("ids")              -> ["1", "2", "3"]
?ids=1&ids=2       q.getlist("ids")              -> ["1", "2"]
?ids=1,2&ids=3     q.getlist("ids")              -> ["1", "2", "3"]
?ids=1, 2 ,3       q.getlist("ids")              -> ["1", "2", "3"]
?ids=1,,2,         q.getlist("ids")              -> ["1", "2"]
?ids=              q.getlist("ids")              -> []
?ids=              q.getlist("ids", required=True) -> 400
?ids=1,2&ids=3     q.getlist("ids", split=False) -> ["1,2", "3"]
?ids= 1 , 2        q.getlist("ids", strip=False) -> [" 1 ", " 2"]
```

```python
"page" in q        # True
q.keys()           # ["page", "status", "q"]
```

### Headers

`request.headers` works like `query_params`: read-only, `get` and `getlist`,
no `[]`. Names are case-insensitive.

```python
# Content-Type: application/json
# Accept: text/html, application/json
# Accept: */*
# X-Request-ID: abc123

h = request.headers

h.get("content-type")                   # "application/json"
h.get("Content-Type")                   # "application/json"
h.get("x-trace-id")                     # None
h.get("x-trace-id", "none")             # "none"
h.get("authorization", required=True)   # 400: Missing header 'authorization'
h.get("accept")                         # "text/html, application/json"

h.getlist("accept")                     # ["text/html", "application/json", "*/*"]
h.getlist("accept", split=False)        # ["text/html, application/json", "*/*"]

"x-request-id" in h                     # True
h.keys()                                # ["content-type", "accept", "x-request-id"]
```

`get` returns the first value when a header repeats, the same as
`query_params`. `getlist` splits on commas, flattens repeated headers, strips,
and drops empty items. Commas inside quoted strings don't split:

```
Accept: text/plain; x="a,b", text/html   -> ['text/plain; x="a,b"', "text/html"]
```

### Cookies

`request.cookies` is parsed from the `Cookie` header. It has `get` only;
cookie names don't meaningfully repeat.

```python
# Cookie: session=abc123; theme=dark

c = request.cookies

c.get("session")                  # "abc123"
c.get("lang")                     # None
c.get("lang", "en")               # "en"
c.get("session", required=True)   # 400 if missing
"theme" in c                      # True
```

Names are case-sensitive, unlike headers. If a name repeats, `get` returns
the first value.

### Reading the body

There are two ways, and you pick one per request. The body can only be read
off the socket once.

```python
class ShipmentCreateHandler(popplers.Handler):
    async def post(self, request):
        # Bytes: the whole body, buffered in memory.
        raw = await request.body()

        # Stream: chunks as they arrive, for large uploads.
        async for chunk in request.stream():
            ...
```

`body()` buffers and caches, so calling it twice is fine. `stream()` reads
straight off the socket, so it can't be combined with `body()` or called
twice.

```
stream() called twice         -> raises
```

### JSON

The request only gives you bytes. For JSON, inherit from `rest.JSONHandler`
instead of `Handler`. Its `before` hook rejects the wrong `Content-Type` on
`POST`, `PUT`, and `PATCH` before the body is read, and `parse_json` turns
bytes into data. You still read the body yourself.

```python
import popplers


class ShipmentCreateHandler(popplers.rest.JSONHandler):
    async def post(self, request):
        body = await request.body()
        data = self.parse_json(body)
        ...
```

```
POST /shipments '{"recipient": "Lrrr"}'     -> data == {"recipient": "Lrrr"}
POST /shipments '{bad'                      -> 400 "Malformed JSON: Expecting property
                                               name enclosed in double quotes at line 1
                                               column 2"
POST /shipments, Content-Type: text/plain   -> 415 "Expected Content-Type application/json,
                                               got text/plain", body never read
GET /shipments, no Content-Type             -> fine, GET has no body
```

To change the policy, subclass it, for example to accept another media type:

```python
class APIHandler(popplers.rest.JSONHandler):
    async def before(self, request):
        if request.headers.get("content-type") == "application/vnd.planetexpress+json":
            return None
        return await super().before(request)
```

### Raw access

Anything not wrapped above is in `request.scope`, the raw ASGI dict.

## 5. Responses

One `Response` class: `body`, `status_code` (default 200), and `headers`.
Every verb method must return one.

```python
popplers.Response("Good news, everyone!\n")
popplers.Response(body=b"%PDF...", headers={"content-type": "application/pdf"})
popplers.Response(
    body="created",
    status_code=201,
    headers={"location": "/shipments/1"},
)
popplers.Response(status_code=204)
```

`body` is `str`, `bytes`, or an async generator. A `str` is encoded as UTF-8.

| Body            | Default `content-type`       | Sent as                        |
| --------------- | ---------------------------- | ------------------------------ |
| `str`           | `text/plain; charset=utf-8`  | one chunk, with Content-Length |
| `bytes`         | `application/octet-stream`   | one chunk, with Content-Length |
| async generator | `application/octet-stream`   | chunked, as it's generated     |
| empty           | none                         | no body                        |

A `content-type` in `headers` always wins over the default.

### Streaming

```python
class DispatchFeedHandler(popplers.Handler):
    async def get(self, request):
        async def updates():
            for shipment_id in SHIPMENTS:
                yield f"shipment {shipment_id}: in transit\n"
                await asyncio.sleep(1)

        return popplers.Response(
            body=updates(),
            headers={"content-type": "text/plain"},
        )
```

### Headers

`headers=` takes a dict, or a list of pairs when a name repeats. After
construction, `response.headers` has the same `get`/`getlist` as request
headers, plus:

```python
r = popplers.Response("ok")
r.headers.set("cache-control", "no-store")  # replace any existing values
r.headers.append("vary", "accept")          # add another line
r.headers.delete("vary")                    # remove every line
```

### JSON

`JSONHandler.serialize_json` is the complement of `parse_json`: data in,
bytes out. It uses `rest.JSONEncoder`, which handles the types APIs commonly
return:

```
datetime, date, time  -> "3000-01-01T00:00:00+00:00"   (ISO 8601)
UUID                  -> "5d6fe448-04bf-40af-b084-dac7808f4113"
Decimal               -> "19.99"   (a string, so no precision is lost)
Enum                  -> its value
set, frozenset        -> a list
```

To swap in your own, subclass it and set `json_encoder` on your
`rest.JSONApp`. Handlers and error bodies both use it:

```python
class PlanetExpressEncoder(popplers.rest.JSONEncoder):
    def default(self, value):
        if isinstance(value, decimal.Decimal):
            return float(value)
        return super().default(value)


class PlanetExpressApp(popplers.rest.JSONApp):
    json_encoder = PlanetExpressEncoder
```

```python
class ShipmentCreateHandler(popplers.rest.JSONHandler):
    async def post(self, request):
        data = self.parse_json(await request.body())
        shipment = save_shipment(data)
        return popplers.Response(body=self.serialize_json(shipment), status_code=201)
```

`JSONHandler`'s `after` hook sets `content-type: application/json` on any
response with a body that doesn't already have one, so handlers don't repeat
it. A handler that sends something else, like a CSV export, sets its own.

### Cookies

```python
r = popplers.Response("ok")
r.set_cookie("session", "abc123", max_age=3600)
r.set_cookie(
    "prefs", "dark",
    expires=datetime(3000, 1, 1, tzinfo=UTC),
    path="/", domain="planetexpress.earth",
    secure=True, httponly=True, samesite="lax",
)
r.delete_cookie("session")
```

Each `set_cookie` adds its own `Set-Cookie` line. `delete_cookie` sets an
expired cookie with the same name.

### Rules

```
popplers.Response(status_code=204, body="x") -> raises; 204/304 have no body
head() returns a body                       -> headers sent, body dropped
get() returns a dict                        -> 500: ShipmentRetrieveHandler.get
                                               returned dict, expected
                                               Response
```

A `Response` can be changed until it starts sending, which is how `after`
adds headers. Once sending starts, the status code and headers are locked.

## 6. Errors

Raise `HTTPError` from anywhere in a handler or hook; the app turns it into
a response. The body is plain text: the error's message, or the status
phrase, like "Not Found".

```python
raise popplers.HTTPError(status_code=404, developer_message="Shipment not found")
raise popplers.HTTPError(status_code=404)
```

```
HTTPError(404, "Shipment not found")  -> 404 "Shipment not found\n"
HTTPError(404)                        -> 404 "Not Found\n"
no route matches                      -> 404 "Not Found\n"
POST to a GET-only handler            -> 405 "POST not allowed\n", Allow: GET
unhandled exception                   -> 500 "Internal Server Error\n", traceback logged
validation failure                    -> 422 "weight_kg: Must be >= 0; ...\n"
```

Override `App.handle_error` to change the format, and `App.handle_exception`
to report or map unexpected exceptions.

### JSON errors

`rest.JSONApp` sends every error as a JSON object instead, with a message
for each audience:

- `user_message`: safe to show an end user.
- `developer_message`: for any developer calling the API, so no internals
  and no other people's data.
- `debug_message`: internals for you, like database text with values or the
  exception behind a 500. Optional, and only present when set. It's meant to
  be hidden in production by a setting that doesn't exist yet.

Plus an `error_code` for client code to check. Validation errors add
`object_errors` and `field_errors`.

```python
app = popplers.rest.JSONApp(router=router)

raise popplers.HTTPError(
    status_code=404,
    developer_message="No shipment with id 999",
    user_message="We couldn't find that shipment.",
    error_code="SHIPMENT_NOT_FOUND",
)
```

```
GET /shipments/999    -> 404 {"error_code": "SHIPMENT_NOT_FOUND",
                              "user_message": "We couldn't find that shipment.",
                              "developer_message": "No shipment with id 999"}
duplicate crew member -> 409 {"error_code": "UNIQUE_VIOLATION",
                              "user_message": "That already exists.",
                              "developer_message": "Unique constraint \"crew_member_pkey\" violated",
                              "debug_message": "duplicate key value violates unique constraint
                                  \"crew_member_pkey\". Key (crew_id, staff_id)=(1, 2)
                                  already exists."}
invalid input         -> 422 {"error_code": "VALIDATION_FAILED",
                              "user_message": "Some of the information provided isn't valid.",
                              "developer_message": "Validation failed",
                              "object_errors": [], "field_errors": {...}}
unhandled exception   -> 500 {"error_code": "INTERNAL_SERVER_ERROR",
                              "user_message": "Something went wrong on our end.",
                              "developer_message": "Internal Server Error",
                              "debug_message": "RuntimeError: Bender pawned the server for scrap"}
```

`error_code` defaults to the status name (`NOT_FOUND`), `developer_message`
to the status phrase, and `user_message` to `developer_message`.

### Streaming and disconnects

Once a response starts sending, its status and headers are already on the
wire, so an error can't become an error response anymore.

```
client hangs up while sending the body      -> request stops quietly
generator raises after the first chunk      -> logged as "Error while sending
                                               GET /feed", connection closed;
                                               the client sees a cut-off body
client hangs up while we stream to it       -> stream stops, generator closed
                                               (its finally blocks run)
```

Detecting the hang-up is what lets an endless stream, like live updates,
ever end:

```python
class DispatchFeedHandler(popplers.Handler):
    async def get(self, request):
        async def updates():
            try:
                while True:
                    yield await next_dispatch_update()
            finally:
                await unsubscribe()  # runs when the client leaves

        return popplers.Response(updates())
```

## 7. App-wide hooks

There's no middleware stack. Per-handler behavior goes in a base class's
`before` and `after`, like auth or JSON handling. App-wide behavior goes in
`App.before` and `App.after`, which work the same way around every request.

```
App.before -> routing -> Handler.before -> verb method -> Handler.after -> App.after
```

- `App.before(request)` runs first, before routing. It returns None to
  continue, or a Response to stop early.
- `App.after(request, response)` runs last, on every response, including
  unknown paths, 405s, error responses, and 500s. It returns the response to
  send.

```python
class PlanetExpressApp(popplers.rest.JSONApp):
    async def before(self, request):
        if request.method == "OPTIONS":  # a CORS preflight
            return popplers.Response(status_code=204, headers=CORS_HEADERS)

    async def after(self, request, response):
        for name, value in CORS_HEADERS.items():
            response.headers.set(name, value)
        return response
```

```
GET /shipments/1   -> CORS headers on the 200
GET /banana        -> CORS headers on the 404 too, so the browser shows it
OPTIONS /anything  -> 204, the handler never runs
```

### Base class or App hook?

- Only some handlers need it (auth, JSON bodies, permissions): a base class.
  Handlers that shouldn't have it, like `/livez`, just don't inherit it, so
  there are no exemptions to keep in sync.
- Every response needs it, errors and unknown paths included (CORS, request
  IDs, access logs, timing): `App.before` and `App.after`.

Third-party ASGI middleware, like Sentry or OpenTelemetry, wraps the app
from outside: `app = SentryAsgiMiddleware(app)`.

## 8. Startup and shutdown

Subclass `App` and override `startup` and `shutdown`. Each runs once per
process. Shared resources are attributes on the app, reached from handlers
through `self.app`. No globals.

```python
class PlanetExpressApp(popplers.App):
    cache = None

    async def startup(self):
        self.cache = await connect_to_cache(CACHE_URL)

    async def shutdown(self):
        if self.cache:
            await self.cache.close()


class ShipmentRetrieveHandler(popplers.Handler):
    async def get(self, request):
        cached = await self.app.cache.get(...)
        ...


router = popplers.Router(routes=routes)
app = PlanetExpressApp(router=router)
```

```
server starts, startup() succeeds  -> requests are served
server starts, startup() raises    -> shutdown(), then the server exits
server stops                       -> shutdown()
```

## 9. Postgres

`popplers.pg` is a connection pool and a few query helpers on psycopg 3: raw
SQL in, rows out. It's the first piece with a dependency
(`psycopg[binary,pool]`), so import it explicitly with `import popplers.pg`.

### Opening the pool

Open it in `startup` and close it in `shutdown`.

```python
import popplers
import popplers.pg


class PlanetExpressApp(popplers.rest.JSONApp):
    async def startup(self):
        self.db = popplers.pg.Database(url=DATABASE_URL, min_size=1, max_size=10)
        await self.db.open()

    async def shutdown(self):
        if self.db:
            await self.db.close()
```

### When the database is down

`open()` doesn't wait for Postgres. The server starts even if the database
is down, and the pool keeps reconnecting in the background. A query waits
up to `timeout` seconds (10 by default) for a connection, then fails with a
503.

Pair it with two health checks: liveness never touches the database, so
k8s doesn't restart pods over a database outage, and readiness pings it, so
k8s stops routing traffic until it's back.

```python
class LiveHandler(popplers.Handler):
    async def get(self, request):
        return popplers.Response("ok\n")


class ReadyHandler(popplers.rest.JSONHandler):
    async def get(self, request):
        checks = {  # most important first
            "postgres": "ok" if await self.db.ping() else "unavailable",
        }
        ready = all(status == "ok" for status in checks.values())

        return popplers.Response(
            body=self.serialize_json(checks),
            status_code=200 if ready else 503,
        )
```

```
database up                     -> GET /readyz: 200 {"postgres": "ok"}
database down, server starting  -> starts immediately
GET /livez                      -> 200 "ok"
GET /readyz                     -> 503 {"postgres": "unavailable"}
GET /shipments/3                -> 503 after the timeout
```

k8s only reads the status code; the body tells a person which dependency is
down.

To fail startup instead when the database is unreachable, pass
`Database(url=..., wait=True)`.

### Queries

Parameters are named, `%(name)s`, so a validated dict goes straight in. Each
helper borrows a connection for one query and commits it. `rest.JSONApp`
has a `db` attribute (None until `startup` sets it), and in a
`rest.JSONHandler`, `self.db` is the app's `db`.

```python
sql = "SELECT * FROM shipment WHERE status = ANY(%(status)s)"
shipments = await self.db.fetch_all(sql, {"status": ["pending", "lost"]})
# [{"id": 1, ...}, ...]

sql = "SELECT * FROM shipment WHERE id = %(id)s"
shipment = await self.db.fetch_one(sql, {"id": 42})
# {"id": 42, ...} or None

sql = "SELECT count(*) FROM shipment"
count = await self.db.fetch_value(sql)
# 20

sql = "DELETE FROM shipment WHERE id = %(id)s"
deleted = await self.db.execute(sql, {"id": 42})
# rows affected: 1
```

Each row is an `AttrDict` (from `popplers.datastructures`): a dict whose
columns can also be read as attributes. It's still a dict, so it
serializes to JSON and spreads with `{**row}` as before. Path params are
one too: `request.path_params.id`.

```python
shipment.status     # "lost"
shipment["status"]  # the same
shipment.stauts     # AttributeError: No 'stauts'
```

A column named like a dict method (`items`, `keys`, `get`) is only
reachable with brackets, since the method wins.

Values only ever go in as parameters. When SQL text has to vary, like an
update that sets only the fields sent, build it from your own fixed strings
and column names from a schema, never from client input.

### Optional filters

Write one fixed query, and turn each optional filter off with `NULL`: every
condition is `(param IS NULL OR condition)`, with a cast so Postgres knows
the parameter's type. Give the schema's fields `default=None` so every
parameter is always present.

```python
class ShipmentFiltersSchema(popplers.validation.QueryParamSchema):
    q = popplers.validation.StrField(default=None)
    status = popplers.validation.ListField(
        popplers.validation.ChoiceField(STATUSES),
        default=None,
    )
    max_weight = popplers.validation.FloatField(min=0, default=None)


filters = ShipmentFiltersSchema.validate(request.query_params)

sql = """
    SELECT * FROM shipment
    WHERE
        (%(q)s::text IS NULL OR contents ILIKE '%%' || %(q)s || '%%')
        AND (%(status)s::text[] IS NULL OR status = ANY(%(status)s))
        AND (%(max_weight)s::float8 IS NULL OR weight_kg <= %(max_weight)s)
    ORDER BY id
"""
results = await self.db.fetch_all(sql, filters)
```

```
?status=lost              -> only the status condition applies
?q=kif&max_weight=10      -> search and weight apply
(no params)               -> every shipment
```

`%%` is a literal percent sign. A column name or keyword, like a sort order,
can't be a parameter: map the allowed values to fixed SQL in a dict, and let
the client pick a key.

### Lists: filters, sorting, pagination

A list endpoint takes its params from a `validation.ListSchema`, and a
query function in `queries.py` takes them as keyword arguments: each
filter, then `sort`, `page`, and `page_size`. With a page it runs through
`fetch_page`, which adds the sorting, the page, and the totals; without
one, it returns every match. One function serves the paged endpoint and a
lookup by ids.

```python
class ShipmentListSchema(popplers.validation.ListSchema):
    sortable = ("created_at", "updated_at", "weight_kg", "recipient", "status")
    default_sort = "-created_at"

    status = popplers.validation.ListField(
        popplers.validation.ChoiceField(STATUSES),
        default=None,
    )
    max_weight = popplers.validation.FloatField(min=0, default=None)


async def list_shipments(conn, status=None, max_weight=None, sort=None, page=None, page_size=None):
    sql = """
        SELECT * FROM shipment
        WHERE
            (%(status)s::text[] IS NULL OR status = ANY(%(status)s))
            AND (%(max_weight)s::float8 IS NULL OR weight_kg <= %(max_weight)s)
    """
    params = {"status": status, "max_weight": max_weight}
    if page is None:
        return await conn.fetch_all(sql, params)

    return await conn.fetch_page(sql, params, page=page, page_size=page_size, sort=sort)


class ShipmentListHandler(popplers.rest.JSONHandler):
    async def get(self, request):
        params = ShipmentListSchema.validate(request.query_params)
        page = await queries.list_shipments(self.db, **params)
        return popplers.Response(self.serialize_json(page))
```

The schema's field names are the function's keyword arguments, so the
validated dict splats straight in, and the signature says what it takes.
`await queries.list_shipments(self.db, status=["lost"])` gets every lost
shipment, as a list.

```
GET /shipments?page=2&page_size=10
-> {"items": [...10 shipments...],
    "page": 2, "page_size": 10, "total_items": 500, "total_pages": 50}

GET /shipments?sort=-weight_kg,recipient   -> heaviest first, then by name
GET /shipments?page=99                     -> 200, "items": [] (past the end)
GET /shipments?page_size=20000             -> 422 page_size: Must be <= 10000
GET /shipments?sort=password               -> 422, not a sortable column
```

`ListSchema` adds three fields to yours:

- `page`, from 1.
- `page_size`, 100 by default, up to `max_page_size` (10,000).
- `sort`, a comma list of `sortable` columns, `-` for descending.

`fetch_page(sql, params, page=, page_size=, sort=)` wraps your query,
without its own `ORDER BY` or `LIMIT`, in two queries:

```sql
SELECT * FROM (<your query>) AS rows
ORDER BY weight_kg DESC, recipient ASC, id DESC
LIMIT 10 OFFSET 10

SELECT count(*) FROM (<your query>) AS rows
```

- `id DESC` is always added last, so rows that tie stay in a stable order
  across pages. Pass `tiebreaker=` to use something else.
- Sort keys go into the SQL, so they must come from the allowlist, as
  `ListSchema`'s do. Anything that isn't a plain column name raises.
- Sort keys must be columns your query returns. With joins, alias them:
  `s.created_at AS created_at`.
- On a large table, each sortable column needs an index, and the count gets
  expensive.

### Transactions

For queries that must succeed or fail together, `transaction()` keeps one
connection, commits when the block ends, and rolls back if it raises:

```python
async with self.db.transaction() as tx:
    shipment = await tx.fetch_one(update_sql, data)
    await tx.execute(event_sql, event)
```

The transaction (`tx`) has the same methods as `db`: `fetch_all`,
`fetch_one`, `fetch_value`, `execute`, `fetch_page`, and `transaction`. So a
function written against them works with either. Pass `self.db` to run it on
its own, or `tx` to run it inside a transaction:

```python
async def add_crew_members(conn, crew_id, staff_ids):
    sql = """
        INSERT INTO crew_member (crew_id, staff_id)
        SELECT %(crew_id)s, unnest(%(staff_ids)s::bigint[])
    """
    await conn.execute(sql, {"crew_id": crew_id, "staff_ids": list(staff_ids)})


await add_crew_members(self.db, crew_id=crew_id, staff_ids={3})             # on its own

async with self.db.transaction() as tx:                                      # together
    current = await lock_crew_members(tx, crew_id)                           # {4, 5}
    await remove_crew_members(tx, crew_id=crew_id, staff_ids=current - wanted)  # {5}
    await add_crew_members(tx, crew_id=crew_id, staff_ids=wanted - current)     # {3}
```

```
PUT /crews/b-team {"member_ids": [4, 3]}    -> Zoidberg off, Bender on, Amy untouched
an add fails                                -> the removals roll back too
```

### Locking

Reading rows, then changing them based on what you read, races: another
request can change them in between. Lock what you're about to change with
`SELECT ... FOR UPDATE` inside the transaction, and read after the lock.
A second transaction that wants the same lock waits until the first
commits, then reads the fresh rows.

```python
async def lock_crew_members(conn, crew_id):
    sql = "SELECT id FROM crew WHERE id = %(crew_id)s FOR UPDATE"
    await conn.execute(sql, {"crew_id": crew_id})

    sql = "SELECT staff_id FROM crew_member WHERE crew_id = %(crew_id)s"
    rows = await conn.fetch_all(sql, {"crew_id": crew_id})
    return {row.staff_id for row in rows}
```

Lock the parent, not the children. `FOR UPDATE` only locks rows that
exist, so locking the member rows can't stop someone adding a new one.
Every change to a crew's members takes the crew's lock first instead, so
they queue up, while changes to different crews don't wait on each other.

That makes the database side correct: the result is exactly the list the
last request sent. It doesn't stop that request from undoing someone
else's change it never saw. That's a client-side race, fixed with a
version the client sends back (an ETag and `If-Match`, 412 if it changed);
not built.

`tx.transaction()` inside a transaction is a savepoint: if its block raises,
only its own changes roll back. So a function that opens its own
transaction can still run inside a caller's.

There's no connection per request: a handler borrows one only for its
queries, so the pool isn't held during other work. `db.pool` is the
underlying psycopg pool, for anything the helpers don't cover.

### Constraint errors

`pg.http_error(exc)` turns a database error into an `HTTPError`: a unique
violation is a 409; a foreign key, not-null, or check violation is a 422; no
connection within the timeout is a 503. Call it from `handle_exception` to opt in:

```python
def handle_exception(self, request, exc):
    if error := popplers.pg.http_error(exc):
        return self.handle_error(request, error)

    return super().handle_exception(request, exc)
```

| Postgres error            | Status | `error_code`            | `user_message`                          |
| ------------------------- | ------ | ----------------------- | --------------------------------------- |
| unique violation          | 409    | `UNIQUE_VIOLATION`      | That already exists.                    |
| foreign key violation     | 422    | `FOREIGN_KEY_VIOLATION` | Something this refers to doesn't exist. |
| not-null violation        | 422    | `NOT_NULL_VIOLATION`    | Something required is missing.          |
| check violation           | 422    | `CHECK_VIOLATION`       | That isn't allowed.                     |
| no connection in time     | 503    | `DATABASE_UNAVAILABLE`  | We're having trouble right now. ...     |

`developer_message` names the constraint, like `Unique constraint
"crew_member_pkey" violated`. `debug_message` is Postgres's own text and
detail line, values included, like `Key (crew_id)=(99) is not present in
table "crew".`

## 10. Migrations (popplers-migrate)

Numbered `.sql` files, forward-only. Safe to run from every pod at startup.

- TODO: `migrations/` layout: `001_create_shipments.sql`, `002_...`
- TODO: a file that wraps itself in `BEGIN`/`COMMIT`
- TODO: a `CREATE INDEX CONCURRENTLY` file with no transaction
- TODO: running on startup vs `python -m popplers_migrate` vs a k8s Job

## 11. Validation

`popplers.validation` turns raw input into a clean plain dict, or a 422
listing every field that failed, and shapes output so only declared fields
leave the server. Schemas describe data on the wire, not tables: one schema
per endpoint and direction, no sharing between read and write.

### Schemas

Declare fields as class attributes. Name schemas after what they're for,
with a `Schema` suffix.

```python
class CreateShipmentSchema(popplers.validation.Schema):
    recipient = popplers.validation.StrField(min_length=1, max_length=100)
    destination = popplers.validation.StrField(min_length=1, max_length=100)
    contents = popplers.validation.StrField(max_length=500)
    weight_kg = popplers.validation.FloatField(min=0)


data = CreateShipmentSchema.validate(payload)
# data is a plain dict, ready to use as SQL params
```

In a handler you don't call `validate` yourself: declare the schema, and
read the body through it (see "Declaring schemas on a handler").

```
{"recipient": "Kif", "destination": "Nimbus",
 "contents": "Flowers", "weight_kg": 1.5}       -> data, as sent
{"recipient": "  Kif  ", ...}                   -> recipient == "Kif" (stripped)
{"recipient": "", "weight_kg": "12.5"}          -> 422
    recipient: May not be empty; destination: Required;
    contents: Required; weight_kg: Must be a number
[1, 2, 3]                                       -> 422 Must be a JSON object
```

Types are strict: a JSON string `"12.5"` fails a `FloatField`. Unknown keys
are ignored.

### Fields

| Field                                          | Accepts                        |
| ---------------------------------------------- | ------------------------------ |
| `StrField(min_length, max_length, pattern, strip=True)` | a string, stripped    |
| `IntField(min, max)`                           | a whole number                 |
| `PositiveIntField()`                           | a whole number, 1 or more      |
| `FloatField(min, max)`                         | a number; ints too             |
| `BoolField()`                                  | true or false                  |
| `UUIDField()`                                  | a UUID string, as `uuid.UUID`  |
| `ChoiceField(choices)`                         | one of a fixed set             |
| `DateTimeField()`                              | an ISO 8601 date and time, as `datetime` |
| `DateField()`                                  | an ISO 8601 date, as `date`    |
| `ListField(item, min_length, max_length)`      | a list, each validated by `item` |
| `CustomerSchema()`, any schema instance        | an object, validated by that schema |

Every field takes `required=True`, `default=`, and `nullable=False`. A field
with a default isn't required. An optional field that wasn't sent is left
out of the result, unless it has a default. Required and nullable are
separate: a required, nullable field must be sent, but may be null.

Updates are PUT, with every writable field: there's no PATCH, so there's no
telling "not sent" apart from "null". The body schema is the whole
writable resource:

```python
class BodySchema(popplers.validation.Schema):
    destination_id = popplers.validation.PositiveIntField()
    crew_id = popplers.validation.PositiveIntField(nullable=True)
    contents = popplers.validation.StrField(min_length=1, max_length=500)
```

```
{"destination_id": 3, "crew_id": 1, "contents": "Slurm"}     -> all three
{"destination_id": 3, "crew_id": null, "contents": "Slurm"}  -> crew_id None: off any crew
{"contents": "Slurm"}                                        -> 422 destination_id: Required;
                                                                crew_id: Required
```

A change with side effects gets its own endpoint instead of a field in the
PUT. A shipment's status changes by adding to its history, `POST
/shipments/:id/history {"status": "lost", "note": "Eaten by Nibbler"}`,
which records the entry and sets the status together, so the history
always explains the status. `GET /shipments/:id/history` lists it;
retrieving the shipment doesn't include it.

### Writing a field

A field has two methods. `validate(value)` checks a Python value that should
already have the right type. `parse(text)` converts text, from a query
string or URL segment, then calls `validate`. A schema calls `validate`; a
query param schema and the router call `parse`.

To add a rule to an existing type, subclass that type's field, override
`validate`, and call `super().validate` first. You inherit its type check,
its rules, and its `parse`, so the field works in a JSON body, a query
param, and a route.

```python
class EvenIntField(popplers.validation.IntField):
    def validate(self, value):
        value = super().validate(value)  # an int, within min/max
        if value % 2:
            raise popplers.ValidationError("Must be even")
        return value


class PlanetField(popplers.validation.StrField):
    def validate(self, value):
        value = super().validate(value)  # a string, stripped
        if value.lower() not in PLANETS:
            raise popplers.ValidationError("Unknown planet")
        return value.lower()
```

```
EvenIntField().validate(4)      -> 4
EvenIntField().validate(3)      -> raises "Must be even"
EvenIntField().parse("4")       -> 4  (IntField's parse, then validate)
PlanetField().validate(" Mars") -> "mars"
```

Only a new type with its own text format needs to subclass `Field` directly
and write both methods:

```python
class CoordinateField(popplers.validation.Field):
    def validate(self, value):
        if not (isinstance(value, list) and len(value) == 2):
            raise popplers.ValidationError("Must be [lat, lng]")
        return value

    def parse(self, text):
        lat, sep, lng = text.partition(",")  # "40.7,-74.0"
        if not sep:
            raise popplers.ValidationError("Must be lat,lng")
        return self.validate([float(lat), float(lng)])
```

### Custom rules

`validate_<field>(value)` runs after that field's built-in checks and
returns the final value, so it can transform too. `validate_all(data)` runs
once every field passes, for rules across fields, and returns the final
dict.

Raise `ValidationError` with a message from a field method; it becomes that
field's message. From `validate_all`, a string or list is about the input
as a whole, and a dict names fields.

```python
class CreateShipmentSchema(popplers.validation.Schema):
    ...

    def validate_recipient(self, value):
        if value.lower() == "hypnotoad":
            raise popplers.ValidationError("All glory to the Hypnotoad, but no.")
        return value

    def validate_all(self, data):
        if data["recipient"] == "Lrrr" and data["destination"] == "Earth":
            raise popplers.ValidationError("Lrrr can't receive shipments on Earth")

        if data["destination"] == "Omicron Persei 8" and data["weight_kg"] > 500:
            raise popplers.ValidationError(
                {"weight_kg": "Too heavy for Omicron Persei 8"},
            )
        return data
```

### Query params

Query values are always strings, so `QueryParamSchema` converts them. List
fields read every value with `getlist`. Nested fields aren't allowed.

```python
class ShipmentFiltersSchema(popplers.validation.QueryParamSchema):
    q = popplers.validation.StrField(required=False)
    status = popplers.validation.ListField(
        popplers.validation.ChoiceField(STATUSES),
        required=False,
    )
    max_weight = popplers.validation.FloatField(min=0, required=False)


filters = ShipmentFiltersSchema.validate(request.query_params)
```

```
?status=pending,lost&max_weight=10    -> {"status": ["pending", "lost"], "max_weight": 10.0}
?max_weight=heavy                     -> 422 max_weight: Must be a number
```

### Fields as route types

A field has the `parse(segment)` method the Router expects, so the same
field works in a route. There, a value that fails means the route doesn't
match.

```python
types = {"status": popplers.validation.ChoiceField(STATUSES)}
routes = [("/shipments/status/:status(status)", "GET", ShipmentListByStatusHandler)]
router = popplers.Router(routes=routes, types=types)
```

### Database checks

Uniqueness, foreign keys, and state rules need the database, so they live
in the handler, after `validate`. Raise `ValidationError` there too, so
clients see one error format. Database constraints are the real guarantee:
map their violations to a 409 or 422 as well.

### Output schemas

Responses go through a schema too. `dump` keeps only the declared fields,
so a new column, or a secret like `password_hash`, can't reach a client by
accident. Output schemas are separate from input ones: `CreateShipmentSchema`
in, `ShipmentSchema` out.

```python
class ShipmentSchema(popplers.validation.Schema):
    id = popplers.validation.IntField()
    contents = popplers.validation.StrField()
    status = popplers.validation.ChoiceField(STATUSES)
    crew_id = popplers.validation.IntField(nullable=True)
    created_at = popplers.validation.DateTimeField()


class ShipmentListHandler(BaseShipmentHandler):
    class ResponseSchema(popplers.validation.PageSchema):
        item_schema = ShipmentSchema

    response_schema = ResponseSchema


class ShipmentRetrieveHandler(BaseShipmentHandler):
    response_schema = ShipmentSchema
```

```
ShipmentSchema.dump(row)          -> only id, contents, status, crew_id, created_at
list response_schema.dump(page)   -> {"items": [...], "page": 1, "page_size": 100,
                                      "total_items": 500, "total_pages": 5}
a declared field missing from row -> KeyError: the schema and the query disagree
```

One schema per resource, the same in a list and on its own: every
resource in the example sends the same fields either way, small related
lists included (a staff member's `crews`, a crew's `members`). A related
collection that can grow, like a shipment's history, gets its own
endpoint (`/shipments/:id/history`) rather than riding along.

If a list ever needs to send less than the single object, it can leave
fields out with `exclude` on its `PageSchema`:

```python
class ResponseSchema(popplers.validation.PageSchema):
    item_schema = StaffSchema
    exclude = ["crews"]       # a name StaffSchema doesn't have raises TypeError
```

On a `PageSchema`, `exclude` applies to each item; on any other schema
subclass, to the fields it inherits.

A schema instance is a field, for a nested object: the class is the
schema, an instance of it is a field holding one, with the usual field
options. Lists of objects are a `ListField` of one:

```python
class ShipmentSchema(popplers.validation.Schema):
    customer_id = popplers.validation.IntField()
    customer = CustomerSchema()
    crew_id = popplers.validation.IntField(nullable=True)
    crew = CrewSchema(nullable=True)


class StaffSchema(popplers.validation.Schema):
    crews = popplers.validation.ListField(CrewSchema())
```

Nest a schema class inside the one that uses it, like `CrewSchema` inside
`StaffSchema`, so each reads top to bottom. Another schema can still reach
it as `StaffSchema.CrewSchema`. A nested class is only a class; it becomes
a field when an instance of it is assigned.

### Related objects

A shipment sends both `customer_id` and the customer itself. Load related
objects with small queries, not by building JSON in SQL: one query per
relation, for all the rows being sent at once.

```python
async def add_related(self, shipments):
    customer_ids = list({shipment.customer_id for shipment in shipments})
    customers = {}
    for customer in await queries.list_customers(self.db, ids=customer_ids):
        customers[customer.id] = customer

    for shipment in shipments:
        shipment["customer"] = customers[shipment.customer_id]
```

```sql
SELECT id, name, ... FROM customer
WHERE (%(ids)s::bigint[] IS NULL OR customer.id = ANY(%(ids)s))
```

That's the same `list_customers` the customer list endpoint uses, with an
`ids` filter and no page.

```
GET /shipments/1           -> 1 query for the shipment, 1 per relation
GET /shipments, 100 items  -> 1 for the page, 1 per relation: not 1 per item
```

A query per row would be the N+1 problem: a page of 100 shipments with
three relations would be 301 queries. Batching by id keeps it at four,
whatever the page size.

`PageSchema` is the envelope `fetch_page` returns, with `items` shaped by
`item_schema`.

Every field and schema can also describe itself as JSON Schema, for docs:
`ShipmentSchema().json_schema()`, on an instance, so options like
`nullable` are included. Nothing in the framework generates OpenAPI,
but everything one needs is declared: routes, verbs, path types, query,
body, and response schemas, and permissions.

### Declaring schemas on a handler

A `JSONHandler` declares the schema for its query params, its body, and
its response in `query_schema`, `body_schema`, and `response_schema`, set
like `permissions`. A schema only this handler uses is a class declared in
the handler, then assigned; a shared one is just assigned. The handler
reads its input and builds its response through them, so what's declared
is what runs:

```python
class ShipmentListHandler(auth.AuthedHandler):
    class QuerySchema(popplers.validation.ListSchema):
        sortable = ("created_at", "weight_kg")
        default_sort = "-created_at"

        status = popplers.validation.ListField(
            popplers.validation.ChoiceField(STATUSES),
            default=None,
        )

    class ResponseSchema(popplers.validation.PageSchema):
        item_schema = ShipmentSchema

    query_schema = QuerySchema
    response_schema = ResponseSchema

    async def get(self, request):
        params = self.query()                # validated by query_schema
        page = await queries.list_shipments(self.db, **params)
        return self.respond(page)            # shaped by response_schema


class ShipmentCreateHandler(auth.AuthedHandler):
    class BodySchema(popplers.validation.Schema):
        contents = popplers.validation.StrField(min_length=1, max_length=500)
        weight_kg = popplers.validation.FloatField(min=0)

    body_schema = BodySchema
    response_schema = ShipmentSchema         # shared with retrieve and update

    async def post(self, request):
        data = await self.body()             # parsed, validated by body_schema
        ...
        return self.respond(shipment, status_code=201)
```

No signature is inspected: `query()`, `body()`, and `respond()` read those
class attributes, the way `authorize` reads `permissions`. Calling one
that isn't declared is a bug in the handler, so it raises TypeError, a 500.
A handler with nothing to validate or shape, like a DELETE that answers
204, declares nothing.

Nesting goes inward, not sideways. A class body can use a class nested
earlier in the same body, so a nested `ResponseSchema` can nest its own
`ItemSchema` and use it. But it can't see a class nested beside it in the
handler: Python doesn't treat a class body as an enclosing scope. Nest the
child inside the schema that uses it, or put a schema several handlers
share at module level.

### Error shape

A failure has two parts: `object_errors`, messages about the input as a
whole, and `field_errors`, each field's errors. Both keys are always
present, empty when there's nothing in them. Every rule a field breaks is listed,
except that a wrong type stops further checks on that field. A plain field's
errors are a list of messages. A nested object or list field's errors are
always the full shape again, with list items keyed by index, so the shape of
each field's errors is set by the schema, not by what went wrong. With
`rest.JSONApp`:

```json
{"error_code": "VALIDATION_FAILED", "developer_message": "Validation failed",
 "object_errors": ["Lrrr can't receive shipments on Earth"],
 "field_errors": {}}

{"error_code": "VALIDATION_FAILED", "developer_message": "Validation failed",
 "object_errors": [],
 "field_errors": {
   "code": ["Must be at least 3 characters", "Must match [A-Z]+"],
   "weight_kg": ["Must be a number"],
   "address": {"object_errors": [],
               "field_errors": {"planet": ["Required"]}},
   "stops": {"object_errors": ["Must be a list"], "field_errors": {}},
   "tags": {"object_errors": ["Must have at most 2 items"],
            "field_errors": {"0": ["Must be at most 3 characters"]}}
 }}
```

The plain-text App puts it on one line:
`code: Must be at least 3 characters, Must match [A-Z]+; weight_kg: ...`.

## 12. Auth

`popplers.auth` handles tokens and passwords, with no tables and no user
model. Which user a credential belongs to is up to your app: your table,
your query, your base class.

```python
popplers.auth.bearer_token(request)    # the token from Authorization: Bearer, or None
popplers.auth.new_token(prefix="pe_")  # a new random token, to show the user once
popplers.auth.hash_token(token)        # its SHA-256 hash, the only thing you store

popplers.auth.basic_credentials(request)              # (username, password) from Basic, or None
await popplers.auth.hash_password(password)           # "scrypt$16384$8$1$<salt>$<hash>"
await popplers.auth.verify_password(password, stored) # True or False
```

For argon2id, the current first choice, install the `argon2` extra and use
`popplers.argon2`, with the same two functions. Each module verifies the
other's hashes, since the hash string names its algorithm, so an app can
switch without resetting anyone's password:

```python
await popplers.argon2.hash_password(password)    # "$argon2id$v=19$m=65536,t=3,p=4$<salt>$<hash>"
await popplers.argon2.verify_password(password, stored)  # argon2id or scrypt
popplers.argon2.needs_rehash(stored)             # True for scrypt or older settings
```

### Requiring a signed-in user

Put the check in a base class's `before`. Handlers that need a user inherit
it; public ones, like `/livez`, just don't, so there's nothing to exempt.

```python
class AuthedHandler(popplers.rest.JSONHandler):
    async def before(self, request):
        await super().before(request)

        self.account = await self.authenticate(request)
        if not self.account:
            raise popplers.HTTPError(
                status_code=401,
                developer_message="Missing or invalid credentials",
                user_message="Please sign in.",
                headers={"www-authenticate": 'Bearer, Basic realm="Planet Express"'},
            )

    async def authenticate(self, request):
        if token := popplers.auth.bearer_token(request):
            return await account_for_token(self.db, token)

        if credentials := popplers.auth.basic_credentials(request):
            email, password = credentials
            return await account_for_password(self.db, email, password)

        return None


class ShipmentRetrieveHandler(AuthedHandler): ...   # needs a token
class LiveHandler(popplers.Handler): ...            # public
```

```
GET /shipments, no credentials        -> 401, WWW-Authenticate: Bearer, Basic ...
GET /shipments, bad token             -> 401
GET /shipments, valid token           -> 200, self.account is the signed-in user
GET /shipments, -u leela@planetexpress.com:leela-dev     -> 200
GET /shipments, -u leela@planetexpress.com:pe_dev_leela  -> 401; Basic is always a password
GET /livez, no credentials            -> 200
```

### Permissions

401 means "who are you?"; 403 means "I know who you are, and no."

Check permissions, never roles. A permission is a verb on a kind of thing,
like `shipment.update`. A `Role` is a named set of them, and a `Policy` is
every role the app has, passed to the App like the router. Adding a role, or
changing what one can do, is an edit to the policy, not to every handler
that checked `if role == "admin"`.

```python
policy = popplers.auth.Policy(roles=[
    popplers.auth.Role(
        name="owner",
        permissions={
            "*",
        },
    ),
    popplers.auth.Role(
        name="staff",
        permissions={
            "shipment.*",
            "planet.read",
        },
    ),
    popplers.auth.Role(
        name="crew_manager",
        permissions={
            "crew.manage",
        },
    ),
    popplers.auth.Role(
        name="customer",
        permissions={
            "shipment.read",
        },
    ),
])
router = popplers.Router(routes=routes)
app = PlanetExpressApp(router=router, policy=policy)
```

A handler lists the permissions it requires. The account needs every one
in the list, and an empty list means any signed-in account:

```python
class ShipmentUpdateHandler(AuthedHandler):
    permissions = ["shipment.update"]


class MeRetrieveHandler(AuthedHandler):
    permissions = []
```

The signed-in account is a `popplers.auth.Account`: a small contract, not
a table or a model. It has `id`, `email`, `roles`, and `is_active`, taken
as keyword arguments, so the framework never sees your row's shape. The
caller turns role names into `Role`s with the policy; holding the Roles
themselves, the account needs no policy to answer `can`:

```python
account = popplers.auth.Account(
    id=row.id,
    email=row.email,
    roles=self.app.policy.get_roles(row.roles),  # ["staff", "crew_manager"] -> Roles
    is_active=row.is_active,
)
account.permissions  # {"shipment.*", "crew.manage", ...}, every role's, together
account.can("shipment.update")  # True: "shipment.*" covers it
```

Subclass it for what your app needs beyond that. Planet Express adds the
staff and customer ids, for scoping:

```python
class PlanetExpressAccount(popplers.auth.Account):
    def __init__(self, id, email, roles, is_active, staff_id, customer_id):
        super().__init__(id=id, email=email, roles=roles, is_active=is_active)
        self.staff_id = staff_id
        self.customer_id = customer_id
```

Then the check reads as a sentence: what does this request require, and
what of it can't the account do?

```python
class AuthedHandler(popplers.rest.JSONHandler):
    permissions = None

    async def before(self, request):
        await super().before(request)

        row = await self.authenticate(request)  # or 401
        self.account = PlanetExpressAccount(...)  # as above
        if not self.account.is_active:
            raise account_disabled()  # 403

        self.authorize(request)

    def required_permissions(self, request):
        return self.permissions  # ["shipment.update"], or None

    def authorize(self, request):
        required = self.required_permissions(request)
        if required is None:
            raise popplers.HTTPError(status_code=403, developer_message=f"{type(self).__name__} lists no permissions")

        missing = [
            permission
            for permission in required
            if not self.account.can(permission)
        ]
        if missing:
            raise popplers.HTTPError(status_code=403, developer_message=f"Missing permissions: {', '.join(missing)}")
```

`shipment.*` grants every `shipment.` permission and `*` grants
everything. Roles combine: an account's permissions are every permission
of every role it has. From `popplers.auth`, that's `Role`, `Policy` (with
`get_roles(names)`), `Account`, and `has_permission(granted, permission)`,
which `Account.can` calls.

```
GET /me, pe_dev_farnsworth     -> {"roles": ["owner"], "permissions": ["*"], ...}
GET /me, pe_dev_leela          -> {"roles": ["staff", "crew_manager"], ...}
POST /shipments, pe_dev_lrrr   -> 403 "Missing permissions: shipment.create"
PUT /crews/b-team, fry         -> 403 "Missing permissions: crew.manage"
```

Everything fails closed. A verb missing from `permissions` is a 403, not
open, so forgetting to list one denies access instead of granting it. `[]`
is different: you wrote it on purpose, so it means no permissions beyond
signing in. It's never public, since `before` has already required an
account. A bare string instead of a list raises a TypeError, since it would
otherwise be checked letter by letter. A role name the policy doesn't have
is skipped, so a typo or a stale role in the database grants nothing.

Where role names come from is up to the app. Here they're an
`account.roles text[]` column: a login's roles belong to the login, not to
the staff or customer row. No CHECK constraint or enum: the policy is the
list of roles. Anything that writes a
role should check it against `policy.roles`. A SaaS app might read roles
from a membership table instead. Roles that customers build themselves
would mean storing them as rows naming code-defined permissions, and
building `Role`s from them; not built.

### Scoping rows

One URL serves everyone, and who's asking decides which rows they see.
Staff see every shipment; a customer sees only their own, at the same
`/shipments`. Permissions say what an account may do; scope says which rows.
Scope limits the query, not the URL.

`customer_scope()` is the one place that limit is decided: None for staff,
meaning everything, or the customer's own id. Every query on customer data
takes it, with the usual NULL guard:

```python
class ShipmentListHandler(AuthedHandler):
    async def get(self, request):
        params = self.query()
        if customer_id := self.customer_scope():
            params["customer_id"] = customer_id
        ...

```

```sql
WHERE
    shipment.id = %(id)s
    AND (%(customer_id)s::bigint IS NULL OR shipment.customer_id = %(customer_id)s)
```

```
GET /shipments, pe_dev_leela                 -> 200, all 500
GET /shipments, pe_dev_lrrr                  -> 200, Lrrr's 27
GET /shipments?customer_id=1, pe_dev_lrrr    -> 200, still Lrrr's 27
GET /shipments/<lrrr's>, pe_dev_lrrr         -> 200
GET /shipments/<mom's>, pe_dev_lrrr          -> 404, not 403: don't reveal it exists
PUT /shipments/<lrrr's>, pe_dev_lrrr         -> 403 "Missing permissions: shipment.update"
```

An account that's neither staff nor a customer gets a 403 from
`customer_scope()`, never None, since None means everything. The stronger
version is Postgres row-level security, where the database itself refuses
other customers' rows; not built.

### Accounts

A login and a business record are different things, so they get different
tables. `account` is anyone who can log in, and knows nothing about the
business. Staff and customers point at it, and most customers have no
account at all:

```sql
CREATE TABLE account (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email          text NOT NULL UNIQUE,   -- stored lowercased
    password_hash  text,
    roles          text[] NOT NULL DEFAULT '{}',
    is_active      boolean NOT NULL DEFAULT true,
    last_login_at  timestamptz,
    ...
);

ALTER TABLE staff ADD account_id bigint UNIQUE REFERENCES account (id);
ALTER TABLE customer ADD account_id bigint UNIQUE REFERENCES account (id);
```

Secrets stay out of the business tables, so `SELECT staff.*` can't leak a
password hash, and a new kind of user later means a new table pointing at
`account`, not a change to it. Looking up a token returns the account with
its `staff_id` and `customer_id`, either of which can be null. Those are
for scoping only; permissions come from `roles`.

Accounts sign in with their email, matched case-insensitively. A disabled
account (`is_active` false) gets a 403 "Account disabled", by token or by
password. `last_login_at` is set on every successful password sign-in,
by /login or Basic; token use updates the token's `last_used_at` instead.

```
GET /me, pe_dev_leela -> {"email": "leela@planetexpress.com", "roles": ["staff", "crew_manager"], "staff_id": 1, ...}
GET /me, pe_dev_lrrr  -> {"email": "lrrr@omicronpersei8.gov", "roles": ["customer"], "customer_id": 18, ...}
GET /me, -u Lrrr@OmicronPersei8.gov:lrrr-dev -> 200, the same account
GET /me, a disabled account's token          -> 403 "Account disabled"
```

### Tokens

Store only the hash, in your own table:

```sql
CREATE TABLE api_token (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id    bigint NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    name          text NOT NULL,
    token_hash    text NOT NULL UNIQUE,
    expires_at    timestamptz,
    revoked_at    timestamptz,
    last_used_at  timestamptz,
    ...
);
```

A token is shown once, when it's created, and never again:

```
POST /tokens {"name": "laptop", "expires_in_days": 30}
-> 201 {"id": 4, "name": "laptop", "token": "pe_Zn9VU...", "expires_at": "..."}

DELETE /tokens/4       -> 204; the token stops working immediately
DELETE /tokens/<other> -> 404; you can only revoke your own
```

The prefix names your app, like GitHub's `ghp_` or Stripe's `sk_live_`, so
your tokens are recognizable in logs and secret scanners can flag leaked
ones. Each app picks its own; there's no default.

Opaque tokens can be revoked instantly and need no dependencies, at the cost
of one indexed query per request.

### Passwords

Hashed with scrypt from the standard library: slow on purpose (about 20 ms
and 16 MB each), so a leaked table can't be guessed through quickly. Both
functions run scrypt in a thread, so other requests carry on meanwhile. The
cost settings are stored in each hash, so they can be raised later without
breaking old ones.

```python
async def check_password(db, email, password):
    login = await queries.get_password_hash(db, email)
    if not await popplers.auth.verify_password(password, login and login.password_hash):
        return None

    return login.id
```

`verify_password` with no stored hash still hashes against a dummy, so an
unknown email takes as long as a wrong password, and timing doesn't
reveal which emails have accounts. Only `get_password_hash` reads the hash, and
its row never goes to a client.

Logging in trades a password for an ordinary API token, so everything after
login is the token path:

```
POST /login {"email": "leela@planetexpress.com", "password": "leela-dev"}
-> 201 {"id": 5, "name": "Login", "token": "pe_...", "expires_at": "<30 days>"}

POST /login, wrong password             -> 401 "Invalid email or password"
POST /login, unknown email              -> 401 "Invalid email or password", same time
POST /login, disabled, right password   -> 403 "Account disabled"
POST /login, disabled, wrong password   -> 401, so guessing reveals nothing

PUT /me/password {"current_password": "...", "new_password": "..."}
-> 204
-> 422 field_errors.current_password if it doesn't match
-> 422 field_errors.new_password if it's under 12 characters
```

Changing a password asks for the current one, so a leaked token alone can't
take over the account. Not built: password reset, which needs email; see
the next section for slowing down guessing.

### Rate limiting

Without a limit, anyone can try passwords as fast as the server answers.
`popplers.ratelimit` lets each key (an IP, an email) make a burst of
attempts, then one more per interval:

```python
import datetime

from popplers.ratelimit import Limiter, client_ip

login_ip = Limiter(burst=50, refill_every=datetime.timedelta(minutes=1))
login_email = Limiter(burst=50, refill_every=datetime.timedelta(minutes=5))


class LoginHandler(popplers.rest.JSONHandler):
    async def post(self, request):
        data = await self.body()
        ip, email = client_ip(request), data["email"].lower()
        await login_ip.check(ip)       # 429 before any database or hashing
        await login_email.check(email)

        account_id = await check_password(self.db, data["email"], data["password"])
        if account_id is None:
            await login_ip.hit(ip)     # count failures only
            await login_email.hit(email)
            raise popplers.HTTPError(status_code=401, developer_message="Invalid email or password")

        await login_email.reset(email)  # a success forgives the account, not the IP
        ...
```

```
POST /login, 51st wrong password in a minute
-> 429 {"error_code": "RATE_LIMITED", "user_message": "Too many attempts. Try again in 1 minute."}
   Retry-After: 60
```

`check` refuses without recording, so call it first and a refusal costs a
dictionary lookup: no query, no password hash. `hit` counts an attempt,
`take` checks and counts in one step (for things where every attempt
counts, like sending an email), and `reset` forgets a key.

Why both keys: the IP limit stops one machine guessing; the email limit
stops many machines guessing one account, so it should refill slowly.
Keying by the email as typed, account or not, keeps the limit from
revealing which emails have accounts. Resetting the IP on success would let
an attacker with one real account clear their limit, so only the email is
reset.

The algorithm is GCRA, a leaky bucket that stores one time per key: how far
into the future the key has spent its allowance. Each attempt moves it one
interval later; an attempt that would move it more than `burst` intervals
past now is refused. A refused attempt moves nothing, so hammering costs the
attacker time but can't lock a real person out for longer than one
interval at a time.

Keys live in memory, in the process: tiny (one float per key, swept when
expired, capped at `max_keys`), but reset on restart and not shared between
processes. Run one process, or give `Limiter(store=...)` a shared store with
the same `attempt` method.

`client_ip(request)` finds the caller behind proxies. The connection comes
from your proxy, and the real address is in X-Forwarded-For, which anyone
can also send. Reading right to left, it skips addresses of trusted proxies
(private networks by default) and returns the first other one. That's safe
when the public-facing proxy overwrites the header a client sends, as Caddy
does by default; pass `trusted_proxies` if your proxies aren't on private
addresses.

### Signing in with an identity provider (OIDC)

"Sign in with Google" (or Apple, Microsoft, any OpenID Connect provider),
for a browser. The app is the *relying party*: the provider says who the
person is, and the app decides what that means. Install the `oidc` extra
(httpx2) and `import popplers.oidc`.

```python
google = popplers.oidc.Provider(
    issuer="https://accounts.google.com",
    client_id=settings.GOOGLE_CLIENT_ID,
    client_secret=settings.GOOGLE_CLIENT_SECRET,
    redirect_uri="https://planetexpress.com/auth/google/callback",
)   # scopes default to ("openid", "email", "profile")
```

Two handlers. The first sends the browser to the provider; the second comes
back with a code and trades it for an identity.

```python
PENDING_COOKIE = "oidc_pending"


class GoogleStartHandler(popplers.Handler):
    async def get(self, request):
        url, pending = await google.start()   # extra params: google.start(prompt="select_account")
        response = popplers.Response(status_code=303, headers={"location": url})
        response.set_cookie(
            PENDING_COOKIE, pending, max_age=600, httponly=True, secure=True, samesite="lax"
        )
        return response


class GoogleCallbackHandler(popplers.Handler):
    async def get(self, request):
        identity = await google.finish(request.query_params, request.cookies.get(PENDING_COOKIE))
        # identity.subject         "1078..."  the provider's id for them; never changes
        # identity.email           "leela@planetexpress.com"
        # identity.email_verified  True
        # identity.name            "Turanga Leela"
        # identity.claims          everything in the ID token
        account_id = await queries.account_for_identity(self.app.db, "google", identity)
        ...  # sign them in as any login does, then redirect into the app
```

`pending` is a string holding three random values the callback must see
again: `state`, `nonce`, and the PKCE verifier. Popplers never stores it;
the app keeps it however it keeps things, and a short-lived cookie is the
usual place. It's bound to this browser, and it's useless without the code
the provider hands back to the same browser.

`finish` checks everything before returning, and raises a 401 if anything's
off, so a handler only ever sees a real identity:

```
GET /auth/google/start
-> 303 to https://accounts.google.com/o/oauth2/v2/auth?client_id=...&state=...&nonce=...&code_challenge=...
   Set-Cookie: oidc_pending=...; Max-Age=600; HttpOnly; Secure; SameSite=Lax

GET /auth/google/callback?code=...&state=<matches>        -> the handler runs, with an identity
GET /auth/google/callback?code=...&state=<doesn't match>  -> 401 "Sign-in didn't work. Please try again."
GET /auth/google/callback, no pending cookie (expired)    -> 401, same
GET /auth/google/callback?error=access_denied             -> 401, same (they said no)
code rejected by the provider, or an ID token whose
issuer, audience, expiry, or nonce is wrong               -> 401, same
```

How it works, in order:

1. **Discovery.** The first `start` or `finish` reads
   `<issuer>/.well-known/openid-configuration` for the provider's
   endpoints, and keeps them on the `Provider`. `await google.discover()`
   does it early, from `startup`, so a typo in the issuer fails at boot.
2. **Start.** Makes `state` (ties the callback to this browser, so nobody
   can feed you their own code), a `nonce` (ties the ID token to this
   attempt), and a PKCE verifier, sending only its SHA-256 (the challenge),
   so an intercepted code can't be redeemed without it.
3. **Finish.** Compares `state`, then POSTs the code, the verifier, and the
   client secret to the token endpoint, and checks the ID token it gets
   back: the issuer, that the audience is this client, that it hasn't
   expired (with a minute of leeway), and the nonce.

The ID token's signature isn't checked. The token comes straight from the
provider's token endpoint over TLS, in the app's own request, and OpenID
Connect Core (3.1.3.7) lets a client rely on that instead of checking the
signature. A token that arrives any other way (from a browser, or another
service) would need it; that's not built.

Which account an identity belongs to is the app's business, like everything
in this module: popplers gives you a verified `subject` and email. Match on
`(provider, subject)`, which never changes, not on email, which can.
Linking a new identity to an existing account by email is only safe when
`email_verified` is true.

Not built: refresh tokens and calling the provider's APIs (sign-in needs
neither), logout at the provider, and checking ID token signatures.

## 13. Testing

A test client that calls the ASGI app directly, with no server running.

- TODO: `client = TestClient(app=app)`; `await client.get("/shipments/2")`
- TODO: streaming request and response through the client

## 14. WebSockets and SSE — DEFERRED

Not designed yet; punted for now.

- TODO: server-sent events as a streaming response (`text/event-stream`)
- TODO: WebSockets: ASGI `websocket` scope, handler shape, routing

## 15. Browsable API

Open the API in a browser and every JSON response is a page: every verb
the path answers, each with its handler's docstring and the permissions it
needs, the response with links, and forms built from the handlers'
declared schemas. Like Django REST framework's browsable API, with no
separate docs to keep in step.

`popplers.browsable` is layered and needs Jinja2 (`jinja2`), for its own
pages only. Import it explicitly, and call `render` from the App's `after`:

```python
import popplers.browsable


class PlanetExpressApp(popplers.rest.JSONApp):
    async def after(self, request, response):
        return popplers.browsable.render(
            app=self,
            request=request,
            response=response,
            title="Planet Express API",
        )


routes = [
    ("/", "GET", popplers.browsable.RootHandler),   # every endpoint, with links
    ...
]
```

```
GET /shipments, Accept: text/html          -> 200, an HTML page
GET /shipments, Accept: application/json   -> 200, the JSON, as before
GET /shipments?format=json, in a browser   -> the JSON
GET /me, in a browser, not signed in       -> 401 page; the browser asks for an email and password
GET /livez                                 -> plain text, untouched
```

What the page has:

- Breadcrumbs, and the path's pattern.
- Each verb on the path, with its handler's name, docstring, and
  permissions: a list, or "any signed-in account" for `[]`.
- The status and pretty-printed JSON. Local paths in it, like `/shipments`,
  are links; route patterns like `/shipments/:id(int)` aren't.
- Previous and next links for a page response.
- GET: a form from the GET handler's `query_schema`, filled in from the
  current URL.
- POST, PUT, PATCH: a form from that handler's `body_schema`, plus a raw
  JSON box.
- DELETE: a button, with a confirmation.

Forms send JSON with a small script, since HTML forms can't send PATCH,
DELETE, or JSON. Signing in is the browser's own Basic auth prompt: a 401
page offers only Basic, and the browser remembers the email and password
until it's closed, sending them with every request, the script's included.
That's the simplest thing for now; there's no signing out short of closing
the browser.

Every value is escaped, and each page sends a Content-Security-Policy that
only runs its own script and style, by nonce, and only talks to this
server. Responses that can be HTML or JSON send `Vary: Accept`, so a cache
keeps them apart.
