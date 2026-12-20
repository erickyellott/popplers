# popplers

> It was either this or zitzels

A small ASGI framework for JSON APIs in Python. Handlers are plain classes,
routes are a list, and nothing happens behind your back.

```python
import popplers


class HelloHandler(popplers.Handler):
    async def get(self, request):
        return popplers.Response("Good news, everyone!\n")


router = popplers.Router(routes=[("/", "GET", HelloHandler)])
app = popplers.App(router=router)
```

```sh
uvicorn app:app
```

## Features

- Routing with typed path parameters and automatic `HEAD`, `405`, and `501`.
- JSON apps and handlers, with schemas that validate request bodies, query
  strings, and responses.
- Permissions on handlers, checked against a policy you define.
- Paged list responses.
- Postgres support (`popplers.pg`): a connection pool, query helpers, paging,
  and database errors mapped to HTTP errors.
- A browsable API: open an endpoint in a browser to read and try it.
- Argon2id password hashing (`popplers.argon2`).
- Sign in with Google or any OpenID Connect provider (`popplers.oidc`).

## Install

popplers needs Python 3.14 or newer. The core has no dependencies; extras add
Postgres (`pg`), the browsable API (`browsable`), Argon2 (`argon2`), and
OpenID Connect sign-in (`oidc`).

```sh
uv add "popplers[pg] @ git+https://github.com/erickyellott/popplers"
```

## Principles

1. **No magic.** Nothing inspects a function signature to decide what runs.
   No dependency injection, no self-registration on import.
2. **Explicit over implicit.** Handlers take a request and return a response.
3. **Primitives first.** Helpers layer on top of the basic pieces without
   hiding them.
4. **Small core, layered libraries.** The core owns HTTP. Everything else is a
   separate library that composes with it.
5. **ASGI-native.** No compatibility shims.
6. **Streaming is not a special case.** A buffered body is a one-chunk stream.

## Documentation

`SPEC.md` walks through the whole API by example, one concept per section.
`example/` is a complete app: a shipping company's API with accounts,
permissions, and Postgres.

To run the example, with Postgres running locally:

```sh
createdb popplers
psql -d popplers -f example/schema.sql

cd example
PYTHONPATH=.. uv run --with uvicorn --with "psycopg[binary,pool]" --with jinja2 \
    uvicorn app:app --reload --reload-dir ..
```

Then open <http://localhost:8000/> and sign in as `leela@planetexpress.com`
with `leela-dev`, or:

```sh
curl -u leela@planetexpress.com:leela-dev "localhost:8000/shipments?status=pending,lost"
```

## Status

Early. The API may still change between versions.

## Contributing

Report bugs and suggest changes in the
[issue tracker](https://github.com/erickyellott/popplers/issues).

## License

MIT. See `LICENSE`.
