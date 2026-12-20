"""The core: App, Handler, Request, Response.

Read top to bottom: the App receives an ASGI connection, wraps it in a
Request, routes it to a Handler, and sends back the Response it returns.
"""

import asyncio
import logging
from collections.abc import AsyncIterable
from datetime import datetime
from email.utils import format_datetime
from functools import cached_property
from http import HTTPStatus

from popplers.datastructures import AttrDict, Cookies, Headers, QueryParams
from popplers.errors import ClientDisconnect, HTTPError

logger = logging.getLogger("popplers")


class App:
    """The ASGI application.

    Holds the Router. For each request it builds a Request, routes it to a
    Handler, and sends back the Response the handler returns. Run it with
    any ASGI server, such as `uvicorn module:app`. Optionally holds an
    auth.Policy too, for handlers to check as `self.app.policy`.

    Subclass it to hook into the app:

    - `before` and `after` run around every request, like a Handler's but
      app-wide: unknown paths, 405s, and errors included.
    - `startup` and `shutdown` open and close shared resources, once per
      process. Store them as attributes and reach them from handlers through
      `self.app`.
    - `handle_error` changes how an HTTPError becomes a response.
    - `handle_exception` reports or maps exceptions nothing else caught.

    Example:

        routes = [
            ("/shipments", "GET", ShipmentListHandler),
            ("/shipments/:id(int)", "GET", ShipmentRetrieveHandler),
        ]
        router = Router(routes=routes)
        app = App(router=router)
    """

    def __init__(self, router, policy=None):
        self.router = router
        self.policy = policy

    async def __call__(self, scope, receive, send):
        # The ASGI entry point: the server calls this once per connection.
        match scope["type"]:
            case "http":
                await self.handle_http(scope, receive, send)
            case "websocket":
                await self.handle_websocket(receive, send)
            case "lifespan":
                await self.handle_lifespan(receive, send)
            case other:
                # The ASGI spec says to raise on scope types the app doesn't
                # know.
                raise NotImplementedError(f"Unsupported ASGI scope type {other!r}")

    async def handle_http(self, scope, receive, send):
        """Run one HTTP request through the app.

        Builds the Request, turns errors into responses, and sends the result.
        """
        request = Request(scope=scope, receive=receive)

        try:
            response = await self.before(request)
            if not response:
                response = await self.handle_request(request)
        except HTTPError as error:
            response = self.handle_error(request, error)
        except ClientDisconnect:
            return
        except Exception as exc:
            response = self.handle_exception(request, exc)

        # after runs on every response, errors included. If it raises, the
        # error response it produces is sent as is, without running after again.
        try:
            response = await self.after(request, response)
        except Exception as exc:
            response = self.handle_exception(request, exc)

        # Once sending starts, the status and headers are on the wire, so an
        # error from here on can't become an error response. Log it and stop:
        # the server closes the connection and the client sees the response
        # cut off.
        try:
            await response.send(send, receive, head=request.method == "HEAD")
        except ClientDisconnect:
            return
        except Exception:
            logger.exception("Error while sending %s %s", request.method, request.path)

    async def before(self, request):
        """Run before every request, before routing.

        Return None to continue, or a Response to stop early. Raising an
        HTTPError also stops. Runs for every request, matched or not, so put
        app-wide work here; per-handler work belongs in Handler.before.

        Example:

            async def before(self, request):
                if request.method == "OPTIONS":
                    return Response(status_code=204, headers=CORS_HEADERS)
        """
        return None

    async def after(self, request, response):
        """Run after every request, on the response about to be sent.

        Return the response to send. Runs on every response: handler
        responses, unknown paths, 405s, and error responses.

        Example:

            async def after(self, request, response):
                response.headers.set("x-request-id", request.headers.get("x-request-id", "-"))
                return response
        """
        return response

    async def handle_request(self, request):
        """Route a request and dispatch it to its handler.

        Raises a 404 HTTPError when no path matches, a 501 for a method
        outside METHODS, and a 405 with an Allow header when the path has no
        handler for the method.
        """
        match = self.router.match(request.path)
        if not match:
            raise HTTPError(status_code=404)

        route, params = match
        if request.method not in METHODS:
            raise HTTPError(status_code=501, developer_message=f"{request.method} not implemented")

        handler_cls = route.handler_for(request.method)
        if not handler_cls:
            raise HTTPError(
                status_code=405,
                developer_message=f"{request.method} not allowed",
                headers={"allow": ", ".join(route.allowed_methods())},
            )

        request.path_params = AttrDict(params)
        handler = handler_cls(app=self, request=request)
        return await handler.dispatch()

    def handle_error(self, request, error):
        """Turn an HTTPError into a Response.

        Every error response goes through here, whether raised by a handler or
        by the framework (404, 405, 501). Override it to change the format.

        Example:

            class PlanetExpressApp(App):
                def handle_error(self, request, error):
                    body = json.dumps({"error": error.developer_message})
                    return Response(body=body, status_code=error.status_code)
        """
        # Plain text: the developer message, or the status phrase ("Not Found").
        message = error.developer_message or HTTPStatus(error.status_code).phrase
        response = Response(body=f"{message}\n", status_code=error.status_code)
        for name, value in error.headers.items():
            response.headers.set(name, value)

        return response

    def handle_exception(self, request, exc):
        """Handle an exception nothing else caught.

        Logs the traceback and responds with a 500 through handle_error.
        Override it to report errors elsewhere or map your own exceptions to
        statuses.

        Example:

            class PlanetExpressApp(App):
                def handle_exception(self, request, exc):
                    if isinstance(exc, LookupError):
                        error = HTTPError(status_code=404)
                        return self.handle_error(request, error)
                    return super().handle_exception(request, exc)
        """
        logger.exception("Unhandled error in %s %s", request.method, request.path)
        error = HTTPError(
            status_code=500,
            user_message="Something went wrong on our end.",
            debug_message=f"{type(exc).__name__}: {exc}",
        )
        return self.handle_error(request, error)

    async def handle_websocket(self, receive, send):
        """Reject a websocket connection; they aren't supported yet.

        Closing before accepting rejects the handshake, so the server answers
        the upgrade with a 403.
        """
        message = await receive()
        if message["type"] == "websocket.connect":
            await send({"type": "websocket.close", "code": 1000})

    async def handle_lifespan(self, receive, send):
        """Run startup and shutdown when the server asks.

        A failed startup runs shutdown, then tells the server to exit rather
        than serve requests in a broken state.
        """
        while True:
            message = await receive()
            match message["type"]:
                case "lifespan.startup":
                    try:
                        await self.startup()
                    except Exception as exc:
                        logger.exception("Startup failed")

                        # The server exits without sending lifespan.shutdown,
                        # so close whatever startup managed to open now.
                        try:
                            await self.shutdown()
                        except Exception:
                            logger.exception("Shutdown after failed startup failed")

                        await send({"type": "lifespan.startup.failed", "developer_message": repr(exc)})
                        return

                    await send({"type": "lifespan.startup.complete"})

                case "lifespan.shutdown":
                    try:
                        await self.shutdown()
                    except Exception as exc:
                        logger.exception("Shutdown failed")
                        await send({"type": "lifespan.shutdown.failed", "developer_message": repr(exc)})
                        return

                    await send({"type": "lifespan.shutdown.complete"})
                    return

    async def startup(self):
        """Run once before the server takes requests.

        Override it to open shared resources. If it raises, shutdown runs and
        the server exits.

        Example:

            class PlanetExpressApp(App):
                pool = None

                async def startup(self):
                    self.pool = await asyncpg.create_pool(DATABASE_URL)

                async def shutdown(self):
                    if self.pool:
                        await self.pool.close()
        """

    async def shutdown(self):
        """Run once when the server stops.

        Override it to close what startup opened. It also runs after a failed
        startup, so check that each resource was actually opened.
        """


# Only these verbs ever reach getattr. Anything else is a 501, so a client
# can't send `-X DISPATCH` or `-X __INIT__` and reach an arbitrary method.
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")


class Handler:
    """Base class for request handlers.

    One class per endpoint: a path and a verb. Its async method is named
    after the verb it's routed to: `get`, `post`, `put`, `patch`, `delete`,
    `head`, or `options`. It takes the request and returns a Response. The
    request is also on `self.request`, for helper methods, and the App is on
    `self.app`, for shared resources set up in startup.

    The route table says which verb goes to which class; the Router checks
    the class has the method. Override `before` and `after` to run code
    around the verb method. Share code between endpoints on the same path,
    like loading the shipment, with a base class.

    Example:

        class ShipmentRetrieveHandler(Handler):
            async def get(self, request):
                shipment = SHIPMENTS[request.path_params.id]
                return Response(shipment)


        class ShipmentDeleteHandler(Handler):
            async def delete(self, request):
                SHIPMENTS.pop(request.path_params.id, None)
                return Response(status_code=204)


        routes = [
            ("/shipments/:id(int)", "GET", ShipmentRetrieveHandler),
            ("/shipments/:id(int)", "DELETE", ShipmentDeleteHandler),
        ]
    """

    def __init__(self, app, request):
        self.app = app
        self.request = request

    async def dispatch(self):
        """Run this request's verb method, with the hooks around it: before,
        the verb method, and after. HEAD runs `get` unless there's a `head`.
        """
        request = self.request
        name = request.method.lower()
        if name == "head" and not hasattr(self, "head"):
            name = "get"

        early = await self.before(request)
        if early:
            return self.check_response(early, "before")

        method = getattr(self, name)
        response = self.check_response(await method(request), name)
        return self.check_response(await self.after(request, response), "after")

    async def before(self, request):
        """Run before the verb method.

        Return None to continue, or a Response to stop early, which skips the
        verb method and after. Raising an HTTPError also stops.

        Example:

            async def before(self, request):
                if request.path_params.id not in SHIPMENTS:
                    raise HTTPError(status_code=404, developer_message="Shipment not found")
        """
        return None

    async def after(self, request, response):
        """Run after the verb method.

        Return the response to send: the one passed in, changed or not, or a
        replacement.

        Example:

            async def after(self, request, response):
                response.headers.set("cache-control", "no-store")
                return response
        """
        return response

    def check_response(self, response, name):
        """Raise TypeError unless `response` is a Response."""
        if not isinstance(response, Response):
            raise TypeError(
                f"{type(self).__name__}.{name} returned {type(response).__name__}, "
                "expected Response"
            )

        return response


class Request:
    """The incoming HTTP request.

    Everything except the body is ready when the handler runs: method, path,
    path_params, query_params, headers, cookies, and client. The body may still
    be arriving on the socket, so you read it with `await request.body()` or
    `request.stream()`, and only once.

    `request.scope` is the raw ASGI scope, for anything not wrapped here.

    Example:

        async def get(self, request):
            shipment_id = request.path_params.id
            page = request.query_params.get("page", "1")
            token = request.headers.get("authorization", required=True)
    """

    def __init__(self, scope, receive):
        self.scope = scope
        self.path_params = AttrDict()

        self._receive = receive
        self._body = None
        self._consumed = False

    @property
    def method(self):
        """The HTTP method, such as "GET"."""
        return self.scope["method"]

    @property
    def path(self):
        """The URL path, percent-decoded, such as "/shipments/42"."""
        return self.scope["path"]

    @property
    def query_string(self):
        """The raw query string as bytes, such as b"page=2"."""
        return self.scope["query_string"]

    @cached_property
    def query_params(self):
        """The parsed query string. See QueryParams."""
        return QueryParams.from_query_string(self.query_string)

    @cached_property
    def headers(self):
        """The request headers. See Headers."""
        return Headers.from_asgi(self.scope["headers"])

    @cached_property
    def cookies(self):
        """The cookies from the Cookie header. See Cookies."""
        # HTTP/2 may split cookies across several Cookie headers.
        header = "; ".join(self.headers.getlist("cookie", split=False))
        return Cookies.from_header(header)

    @property
    def client(self):
        """The client's (host, port), or None if the server didn't say."""
        client = self.scope.get("client")
        return tuple(client) if client else None

    @property
    def http_version(self):
        """The HTTP version, such as "1.1"."""
        return self.scope["http_version"]

    @property
    def scheme(self):
        """"http" or "https"."""
        return self.scope.get("scheme", "http")

    @property
    def host(self):
        """The Host header, or the server address if there isn't one."""
        host = self.headers.get("host")
        if host:
            return host

        server = self.scope.get("server")
        return f"{server[0]}:{server[1]}" if server else ""

    @property
    def url(self):
        """The full URL, rebuilt from scheme, host, path, and query string."""
        url = f"{self.scheme}://{self.host}{self.scope.get('root_path', '')}{self.path}"
        if self.query_string:
            url += "?" + self.query_string.decode("latin-1")

        return url

    def dump(self):
        """The request as HTTP text, for debugging.

        The body shows only if it's already been read with body(), since
        reading it here would need an await.

        Example:

            logger.debug(request.dump())
        """
        target = self.path
        if self.query_string:
            target += "?" + self.query_string.decode("latin-1")

        lines = [f"{self.method} {target} HTTP/{self.http_version}"]
        lines += [f"{name}: {value}" for name, value in self.headers.items()]

        if self._body is not None:
            body = describe_body(self._body)
        elif self._consumed:
            body = "<body was streamed>"
        else:
            body = "<body not read>"

        return "\n".join(lines) + "\n\n" + body

    async def stream(self):
        """Yield body chunks as they arrive.

        For bodies too large to hold in memory. It reads straight off the
        socket, so it can't be called twice or combined with body().

        Example:

            async for chunk in request.stream():
                hasher.update(chunk)
        """
        if self._body is not None:
            raise RuntimeError("body() already read the body; stream() can't")
        if self._consumed:
            raise RuntimeError("stream() has already been read")

        self._consumed = True
        while True:
            message = await self._receive()
            if message["type"] == "http.disconnect":
                raise ClientDisconnect()

            chunk = message.get("body", b"")
            if chunk:
                yield chunk

            if not message.get("more_body", False):
                return

    async def body(self):
        """Read the whole body as bytes.

        Buffered in memory and cached, so calling it again is free. It can't
        be combined with stream().
        """
        if self._body is not None:
            return self._body

        if self._consumed:
            raise RuntimeError("stream() already read the body; body() can't")

        self._body = b"".join([chunk async for chunk in self.stream()])
        return self._body


# HTTP forbids a body on these.
NO_BODY_STATUSES = {204, 304}
EPOCH = "Thu, 01 Jan 1970 00:00:00 GMT"


class Response:
    """An HTTP response: status code, headers, and a body.

    The body is a str (encoded as UTF-8), bytes, or an async iterable to
    stream. Without a content-type header, a str defaults to text/plain and
    bytes or a stream to application/octet-stream. A 204 or 304 can't have a
    body.

    A Response can be changed until it starts sending. Then the status code
    and headers are locked.

    Example:

        Response("hello\n")
        Response(status_code=204)
        Response(
            body=json.dumps(shipment),
            status_code=201,
            headers={"content-type": "application/json"},
        )
    """

    def __init__(self, body=b"", status_code=200, headers=None):
        if body is None:
            body = b""

        if not isinstance(body, (str, bytes, AsyncIterable)):
            raise TypeError(
                f"Body must be str, bytes, or an async generator, not {type(body).__name__}"
            )

        if status_code in NO_BODY_STATUSES and body not in (b"", ""):
            raise ValueError(f"A {status_code} response can't have a body")

        self.body = body
        self._status_code = status_code
        self.headers = Headers(pairs=headers or ())
        self._started = False

    @property
    def status_code(self):
        return self._status_code

    @status_code.setter
    def status_code(self, value):
        if self._started:
            raise RuntimeError("The response has started sending")

        self._status_code = value

    def set_cookie(
        self,
        name,
        value,
        max_age=None,
        expires=None,
        path=None,
        domain=None,
        secure=False,
        httponly=False,
        samesite=None,
    ):
        """Add a Set-Cookie header.

        Each call adds its own header line. Options are left off unless
        passed. `expires` takes a datetime or a preformatted string.

        Example:

            response.set_cookie("session", token, max_age=3600, httponly=True)
        """
        for part in (name, value):
            if any(c in part for c in ";,\r\n"):
                raise ValueError(f"Cookie name/value can't contain ; , or newlines: {part!r}")

        parts = [f"{name}={value}"]
        if max_age is not None:
            parts.append(f"Max-Age={int(max_age)}")
        if expires is not None:
            if isinstance(expires, datetime):
                expires = format_datetime(expires, usegmt=True)
            parts.append(f"Expires={expires}")
        if path is not None:
            parts.append(f"Path={path}")
        if domain is not None:
            parts.append(f"Domain={domain}")
        if secure:
            parts.append("Secure")
        if httponly:
            parts.append("HttpOnly")
        if samesite is not None:
            parts.append(f"SameSite={samesite.capitalize()}")

        self.headers.append("set-cookie", "; ".join(parts))

    def delete_cookie(self, name, path=None, domain=None):
        """Tell the client to delete a cookie.

        Sends an expired cookie with the same name. Pass the path and domain
        it was set with.
        """
        self.set_cookie(name, "", max_age=0, expires=EPOCH, path=path, domain=domain)

    def dump(self):
        """The response as HTTP text, for debugging.

        Shows the headers as set so far; send() fills in content-type and
        content-length defaults later.

        Example:

            logger.debug(response.dump())
        """
        phrase = HTTPStatus(self.status_code).phrase
        lines = [f"HTTP/1.1 {self.status_code} {phrase}"]
        lines += [f"{name}: {value}" for name, value in self.headers.items()]

        if isinstance(self.body, AsyncIterable):
            body = "<streaming body>"
        else:
            body = describe_body(self.body)

        return "\n".join(lines) + "\n\n" + body

    async def send(self, send, receive, head=False):
        """Write the response through ASGI `send`.

        The App calls this; handlers don't. It fills in a default content-type
        and content-length. For HEAD it sends the headers and drops the body.
        While streaming, it watches `receive` for the client hanging up, and
        stops the stream if it does.
        """
        self._started = True
        self.headers.lock()

        streaming = isinstance(self.body, AsyncIterable)
        body = self.body.encode("utf-8") if isinstance(self.body, str) else self.body

        headers = Headers(pairs=self.headers.items())
        if "content-type" not in headers:
            if isinstance(self.body, str) and self.body:
                headers.set("content-type", "text/plain; charset=utf-8")
            elif streaming or body:
                headers.set("content-type", "application/octet-stream")

        if not streaming and self.status_code not in NO_BODY_STATUSES:
            headers.set("content-length", str(len(body)))

        await send({
            "type": "http.response.start",
            "status": self.status_code,
            "headers": headers.raw(),
        })

        if head or not streaming:
            if streaming and hasattr(self.body, "aclose"):
                await self.body.aclose()

            await send({"type": "http.response.body", "body": b"" if head else body})
            return

        # Stream and watch for a disconnect at the same time; whichever
        # finishes first cancels the other.
        streaming_task = asyncio.create_task(self.stream_body(send))
        watching_task = asyncio.create_task(wait_for_disconnect(receive))
        done, pending = await asyncio.wait(
            {streaming_task, watching_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        if streaming_task in done:
            streaming_task.result()  # re-raises an error from the stream
        elif hasattr(self.body, "aclose"):
            # The client left: close the generator so its cleanup runs.
            await self.body.aclose()

    async def stream_body(self, send):
        """Send each chunk of a streaming body, then the end of the body."""
        async for chunk in self.body:
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8")
            await send({"type": "http.response.body", "body": chunk, "more_body": True})

        await send({"type": "http.response.body", "body": b"", "more_body": False})


async def wait_for_disconnect(receive):
    """Return once the client hangs up. Any leftover body is ignored."""
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return


def describe_body(body):
    """A body as text if it decodes as UTF-8, otherwise its size."""
    if isinstance(body, str):
        return body

    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return f"<{len(body)} bytes, not text>"
