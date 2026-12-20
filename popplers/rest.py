"""Conveniences for JSON APIs, layered on the core."""

import datetime
import decimal
import enum
import json
import uuid
from http import HTTPStatus

from popplers.core import App, Handler, Response
from popplers.errors import HTTPError, ValidationError


class JSONEncoder(json.JSONEncoder):
    """JSON encoding for the types APIs commonly return.

    - datetime, date, time: ISO 8601 strings, like "3000-01-01T00:00:00+00:00"
    - UUID: its string form
    - Decimal: a string, so no precision is lost
    - Enum: its value
    - set, frozenset: a list

    To change how something encodes, subclass this, override `default`, and
    set `json_encoder` on your JSONApp. Handlers and error bodies both use it.

    Example:

        class PlanetExpressEncoder(JSONEncoder):
            def default(self, value):
                if isinstance(value, decimal.Decimal):
                    return float(value)
                return super().default(value)

        class PlanetExpressApp(JSONApp):
            json_encoder = PlanetExpressEncoder
    """

    def default(self, value):
        match value:
            case datetime.datetime() | datetime.date() | datetime.time():
                return value.isoformat()
            case uuid.UUID() | decimal.Decimal():
                return str(value)
            case enum.Enum():
                return value.value
            case set() | frozenset():
                return list(value)
            case _:
                return super().default(value)


class JSONApp(App):
    """An App whose error responses are JSON objects.

    Every error, from a handler or from the framework (404, 405, 501, 500),
    becomes a JSON object with an error code, a user message that's safe to
    show an end user, a developer message, and a debug message when there is
    one. Validation errors
    always add both `object_errors` (about the input as a whole) and
    `field_errors` (per field), empty when there's nothing in them.

    Set `db` (a popplers.pg.Database) in `startup`, and `json_encoder` to
    change how values encode. JSONHandlers read both from here.

    Example:

        router = Router(routes=routes)
        app = JSONApp(router=router)

    Responses:

        404  {"error_code": "NOT_FOUND", "developer_message": "Not Found",
              "user_message": "Not Found"}
        422  {"error_code": "VALIDATION_FAILED", "developer_message": "Validation failed",
              "user_message": "Some of the information provided isn't valid.",
              "object_errors": [],
              "field_errors": {"weight_kg": ["Must be >= 0"]}}
    """

    db = None
    json_encoder = JSONEncoder

    def handle_error(self, request, error):
        """Turn an HTTPError into a JSON error response."""
        status = HTTPStatus(error.status_code)

        developer_message = error.developer_message or status.phrase
        if isinstance(error, ValidationError):
            developer_message = "Validation failed"

        data = {
            "error_code": error.error_code or status.name,
            "user_message": error.user_message or developer_message,
            "developer_message": developer_message,
        }
        if error.debug_message:
            data["debug_message"] = error.debug_message
        if isinstance(error, ValidationError):
            data["object_errors"] = error.object_errors
            data["field_errors"] = error.field_errors

        response = Response(
            body=json.dumps(data, cls=self.json_encoder),
            status_code=error.status_code,
            headers={"content-type": "application/json"},
        )
        for name, value in error.headers.items():
            response.headers.set(name, value)

        return response


class JSONHandler(Handler):
    """A Handler for JSON APIs. Use it with a JSONApp.

    Its before hook rejects a POST, PUT, or PATCH whose Content-Type isn't
    application/json with a 415, before the body is read. Its after hook sets
    a response's Content-Type to application/json when it has a body and no
    Content-Type yet. parse_json and serialize_json convert between bytes and
    data.

    `query_schema`, `body_schema`, and `response_schema` declare the schemas
    for the query params, the body, and the response: declare a one-off
    schema as a class in the handler and assign it, or assign a shared one.
    `query()`, `body()`, and `respond()` read through them, so what's
    declared is what runs, and a browsable API or docs can show it without
    running anything.

    If you override `before` or `after`, call super() to keep these.

    Override any of it on a subclass, for example to accept another media
    type or change how values encode.

    Example:

        class ShipmentCreateHandler(JSONHandler):
            class BodySchema(Schema):
                contents = StrField(min_length=1, max_length=500)
                weight_kg = FloatField(min=0)

            body_schema = BodySchema
            response_schema = ShipmentSchema

            async def post(self, request):
                data = await self.body()
                shipment = await queries.create_shipment(self.db, data)
                return self.respond(shipment, status_code=201)
    """

    body_methods = ("POST", "PUT", "PATCH")
    query_schema = None
    body_schema = None
    response_schema = None

    @property
    def db(self):
        """The app's `db`, a popplers.pg.Database."""
        return self.app.db

    async def before(self, request):
        """Reject a non-JSON body with a 415, before it's read."""
        if request.method in self.body_methods:
            content_type = request.headers.get("content-type", "")
            media_type = content_type.split(";")[0].strip().lower()
            if media_type != "application/json":
                raise HTTPError(
                    status_code=415,
                    developer_message=(
                        f"Expected Content-Type application/json, got {media_type or 'none'}"
                    ),
                    user_message="The request was sent in a format we can't read.",
                )

        return None

    async def after(self, request, response):
        """Default the Content-Type to application/json for a response with a
        body. A Content-Type the handler set is left alone.
        """
        if response.body and "content-type" not in response.headers:
            response.headers.set("content-type", "application/json")

        return response

    def query(self):
        """The query params, validated by `query_schema`."""
        schema = self.declared_schema("query_schema")
        return schema.validate(self.request.query_params)

    async def body(self):
        """The JSON body, parsed and validated by `body_schema`."""
        schema = self.declared_schema("body_schema")
        payload = self.parse_json(await self.request.body())
        return schema.validate(payload)

    def respond(self, data, status_code=200, headers=None):
        """A JSON response of `data`, shaped by `response_schema`: only the
        declared fields go out.
        """
        schema = self.declared_schema("response_schema")
        return Response(
            body=self.serialize_json(schema.dump(data)),
            status_code=status_code,
            headers=headers,
        )

    def declared_schema(self, name):
        """The schema in attribute `name`. Not declaring one is a bug in the
        handler, so it raises TypeError, a 500.
        """
        schema = getattr(self, name)
        if schema is None:
            raise TypeError(f"{type(self).__name__} declares no {name}")

        return schema

    def parse_json(self, body):
        """Parse JSON bytes into data.

        Raises a 400 HTTPError if the body isn't valid JSON.
        """
        user_message = "The request couldn't be read."

        try:
            return json.loads(body)
        except json.JSONDecodeError as error:
            raise HTTPError(
                status_code=400,
                developer_message=(
                    f"Malformed JSON: {error.msg} at line {error.lineno} column {error.colno}"
                ),
                user_message=user_message,
            ) from None
        except UnicodeDecodeError:
            raise HTTPError(
                status_code=400,
                developer_message="Malformed JSON: the body isn't valid UTF-8",
                user_message=user_message,
            ) from None

    def serialize_json(self, data):
        """Serialize data to JSON bytes, with the app's `json_encoder`."""
        return json.dumps(data, cls=self.app.json_encoder).encode("utf-8")
