"""A browsable API: JSON responses as HTML pages when a browser asks.

Layered, with one dependency: Jinja2 (`jinja2`). Import it explicitly with
`import popplers.browsable`, and call `render` from your App's `after`. A
browser (`Accept: text/html`) gets a page; everything else gets the JSON as
before. `?format=json` gets the JSON in a browser too.

The page shows every verb the path answers, each with its handler's
docstring and the permissions it needs, then the response, and forms built
from the handlers' declared schemas: query params from the GET handler's
`query_schema`, a body from each POST, PUT, and PATCH handler's `body_schema`,
and a DELETE button.

Signing in is the browser's own Basic auth prompt, so a 401 page asks for
an email and password. Your browser remembers them until it's closed.

Example:

    import popplers.browsable

    class PlanetExpressApp(popplers.rest.JSONApp):
        async def after(self, request, response):
            return popplers.browsable.render(
                app=self,
                request=request,
                response=response,
                title="Planet Express API",
            )
"""

import html
import inspect
import json
import re
import secrets
import urllib.parse
from http import HTTPStatus
from pathlib import Path

import jinja2
import markupsafe

from popplers import validation
from popplers.core import Response
from popplers.rest import JSONHandler

environment = jinja2.Environment(
    loader=jinja2.FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=True,
    trim_blocks=True,
    lstrip_blocks=True,
)


def render(app, request, response, title="API"):
    """The response as an HTML page if a browser asked for one, otherwise
    the response unchanged.

    Only JSON responses are rendered; plain text, streams, and empty bodies
    pass through.
    """
    if not is_json(response):
        return response

    # The same URL answers in two formats, so caches must key on Accept.
    response.headers.set("vary", "accept")
    if not wants_html(request):
        return response

    match = app.router.match(request.path)
    route = match[0] if match else None
    nonce = secrets.token_urlsafe(16)

    template = environment.get_template("browsable.html")
    body = template.render(
        title=title,
        nonce=nonce,
        request=request,
        status=HTTPStatus(response.status_code),
        location=response.headers.get("location"),
        breadcrumbs=breadcrumbs(request.path),
        route=describe_route(route) if route else None,
        query_fields=query_fields(route, request) if route else [],
        pages=page_links(request, json.loads(response.body)),
        json_html=json_to_html(json.loads(response.body)),
    )

    page = Response(
        body=body,
        status_code=response.status_code,
        headers={
            "content-type": "text/html; charset=utf-8",
            "content-security-policy": content_security_policy(nonce),
            "vary": "accept",
        },
    )
    for name in ("location", "allow"):
        if value := response.headers.get(name):
            page.headers.set(name, value)

    # Offer only Basic, so the browser shows its sign-in prompt.
    if response.status_code == 401:
        page.headers.set("www-authenticate", basic_challenge(response, title))

    return page


def is_json(response):
    """Whether a response has a JSON body that's all here to render."""
    content_type = response.headers.get("content-type", "")
    return content_type.startswith("application/json") and isinstance(response.body, (bytes, str)) and bool(response.body)


def wants_html(request):
    """Whether the client asked for HTML: a browser, unless ?format=json."""
    if request.query_params.get("format") == "json":
        return False

    return "text/html" in request.headers.get("accept", "")


def breadcrumbs(path):
    """[("/", "/"), ("shipments", "/shipments"), ("42", "/shipments/42")]"""
    crumbs = [("/", "/")]
    href = ""
    for part in path.strip("/").split("/"):
        if part:
            href += f"/{part}"
            crumbs.append((part, href))

    return crumbs


def describe_route(route):
    """What the page shows about a path: each verb it answers, with its
    handler's name and docstring, the permissions it needs, and the form to
    send it.
    """
    verbs = []
    for method, handler in route.handlers.items():
        if method in ("HEAD", "OPTIONS"):
            continue

        body_schema = getattr(handler, "body_schema", None)
        verbs.append({
            "method": method,
            "name": handler.__name__,
            "description": inspect.getdoc(handler) or "",
            "permissions": getattr(handler, "permissions", None),
            "has_body": method in JSONHandler.body_methods,
            "body_fields": form_fields(body_schema) if body_schema else [],
        })

    return {"pattern": route.pattern, "verbs": verbs}


def query_fields(route, request):
    """Form fields for the GET handler's query_schema, filled in from the
    request.
    """
    schema = getattr(route.handlers.get("GET"), "query_schema", None)
    if not schema:
        return []

    return form_fields(schema, values=request.query_params)


def form_fields(schema, values=None):
    """One form input per field of a schema."""
    fields = []
    for name, field in schema.fields.items():
        widget = form_widget(field)
        value = ""
        if values is not None:
            if isinstance(field, validation.ListField):
                value = ",".join(values.getlist(name))
            else:
                value = values.get(name) or ""

        fields.append({"name": name, "required": field.required, "value": value, **widget})

    return fields


def form_widget(field):
    """How to show a field: an input kind, plus the data type the page's
    script converts the text to before sending JSON.
    """
    match field:
        case validation.BoolField():
            return {"kind": "select", "choices": ["true", "false"], "data_type": "bool"}
        case validation.ChoiceField():
            return {"kind": "select", "choices": field.choices, "data_type": "str"}
        case validation.IntField():
            return {"kind": "number", "step": "1", "data_type": "int"}
        case validation.FloatField():
            return {"kind": "number", "step": "any", "data_type": "float"}
        case validation.ListField():
            item = form_widget(field.item)
            hint = "Comma-separated"
            if item.get("choices"):
                hint += ": " + ", ".join(item["choices"])
            return {"kind": "text", "hint": hint, "data_type": "list:" + item["data_type"]}
        case validation.Schema():
            return {"kind": "json", "hint": "JSON", "data_type": "json"}
        case _:
            return {"kind": "text", "data_type": "str"}


def page_links(request, data):
    """Links to the previous and next pages of a page response, or None."""
    if not (isinstance(data, dict) and "page" in data and "total_pages" in data):
        return None

    pairs = urllib.parse.parse_qsl(request.query_string.decode("latin-1"), keep_blank_values=True)

    def link(page):
        params = [(key, value) for key, value in pairs if key != "page"]
        params.append(("page", str(page)))
        return request.path + "?" + urllib.parse.urlencode(params)

    page, total = data["page"], data["total_pages"]
    return {
        "page": page,
        "total_pages": total,
        "previous": link(page - 1) if page > 1 else None,
        "next": link(page + 1) if page < total else None,
    }


# A JSON string that's a local path, like "/shipments", after escaping.
# Patterns like "/shipments/:id(int)" have characters outside this set, so
# they stay plain text.
PATH_STRING_REGEX = re.compile(r'"(/[A-Za-z0-9_\-./]*)"')


def json_to_html(data):
    """Pretty-printed JSON as safe HTML, with local paths as links."""
    text = html.escape(json.dumps(data, indent=2, ensure_ascii=False), quote=False)
    linked = PATH_STRING_REGEX.sub(r'"<a href="\1">\1</a>"', text)
    return markupsafe.Markup(linked)


def content_security_policy(nonce):
    """Only this page's own script and style run, and it only talks to this
    server.
    """
    return "; ".join([
        "default-src 'none'",
        f"script-src 'nonce-{nonce}'",
        f"style-src 'nonce-{nonce}'",
        "connect-src 'self'",
        "form-action 'self'",
        "base-uri 'none'",
        "frame-ancestors 'none'",
    ])


# realm="..." in a WWW-Authenticate header.
REALM_REGEX = re.compile(r'Basic\s+realm="([^"]*)"', re.IGNORECASE)


def basic_challenge(response, title):
    """A Basic-only WWW-Authenticate value, keeping the app's realm."""
    match = REALM_REGEX.search(response.headers.get("www-authenticate", ""))
    realm = match.group(1) if match else title
    return f'Basic realm="{realm}"'


class RootHandler(JSONHandler):
    """Every endpoint in this API. Paths without parameters are links."""

    class ResponseSchema(validation.Schema):
        class EndpointSchema(validation.Schema):
            path = validation.StrField()
            method = validation.StrField()
            name = validation.StrField()
            summary = validation.StrField()

        endpoints = validation.ListField(EndpointSchema())

    response_schema = ResponseSchema

    async def get(self, request):
        endpoints = []
        for route in self.app.router.routes:
            for method, handler in route.handlers.items():
                description = inspect.getdoc(handler) or ""
                endpoints.append({
                    "path": route.pattern,
                    "method": method,
                    "name": handler.__name__,
                    "summary": description.split("\n\n")[0].replace("\n", " "),
                })

        return self.respond({"endpoints": endpoints})
