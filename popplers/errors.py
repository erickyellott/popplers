class HTTPError(Exception):
    """An error to send back to the client.

    Raise it from anywhere in a handler or hook. The App turns it into a
    response through `App.handle_error`.

    - `user_message` is safe to show an end user. Defaults to
      `developer_message`.
    - `developer_message` describes what went wrong for any developer calling
      the API: no internals, no other people's data. Without one, the status
      phrase is used, like "Not Found".
    - `debug_message` holds internals for you: database text with values,
      the exception that caused it. Optional; meant to be hidden in
      production (not built yet).
    - `error_code` is a stable name for client code to check. Defaults to the
      status name, like "NOT_FOUND".

    The plain-text App sends only the developer message; rest.JSONApp sends
    them all.

    Example:

        raise HTTPError(status_code=404)
        raise HTTPError(
            status_code=404,
            developer_message="No shipment with id 999",
            user_message="We couldn't find that shipment.",
            error_code="SHIPMENT_NOT_FOUND",
        )
    """

    def __init__(
        self,
        status_code,
        developer_message="",
        user_message="",
        debug_message="",
        error_code="",
        headers=None,
    ):
        super().__init__(developer_message)
        self.status_code = status_code
        self.developer_message = developer_message
        self.user_message = user_message
        self.debug_message = debug_message
        self.error_code = error_code
        self.headers = headers or {}


class ValidationError(HTTPError, ValueError):
    """Input that failed validation. Sent as a 422.

    Holds two kinds of problems: `object_errors`, a list of messages about the
    input as a whole, and `field_errors`, which maps a field name to its
    errors. A plain field's errors are a list of messages. A nested object or
    list field's errors are always the full shape again, both keys included,
    so a field's error shape depends on the schema, not on what went wrong.

    Pass a string or list for object errors, and a dict for field errors.
    From a `validate_<field>` method, a string becomes that field's message;
    from `validate_all`, a string is about the whole object and a dict names
    fields. It's also a ValueError, which is how a route type says "no
    match".

    Example:

        raise ValidationError("Must be a planet")
        raise ValidationError({"weight_kg": "Too heavy for Omicron Persei 8"})
        raise ValidationError("Lrrr can't receive shipments on Earth")
    """

    def __init__(self, object_errors=None, field_errors=None):
        if isinstance(object_errors, dict):
            object_errors, field_errors = None, object_errors

        if isinstance(object_errors, str):
            object_errors = [object_errors]
        self.object_errors = list(object_errors or [])
        self.field_errors = {
            name: [value] if isinstance(value, str) else value
            for name, value in (field_errors or {}).items()
        }

        super().__init__(
            status_code=422,
            developer_message=summarize(self.object_errors, self.field_errors),
            user_message="Some of the information provided isn't valid.",
            error_code="VALIDATION_FAILED",
        )

    def as_dict(self):
        """{"object_errors": [...], "field_errors": {...}}, both always
        present.
        """
        return {"object_errors": self.object_errors, "field_errors": self.field_errors}

    def for_field(self, field):
        """This error as a field's value: the full shape for a field that
        holds structure (an object or a list), a list of messages otherwise.
        """
        if getattr(field, "structured", False):
            return self.as_dict()

        return self.object_errors


def summarize(object_errors, field_errors):
    """One line of text for a ValidationError, for plain-text responses.

    Example:

        summarize(["Closed today"], {"weight_kg": ["Must be >= 0"]})
        # "Closed today; weight_kg: Must be >= 0"
    """
    parts = list(object_errors)
    for name, value in field_errors.items():
        if isinstance(value, dict):
            text = summarize(value.get("object_errors", []), value.get("field_errors", {}))
        else:
            text = ", ".join(value)
        parts.append(f"{name}: {text}")

    return "; ".join(parts)


class ClientDisconnect(Exception):
    """The client hung up before the request body finished arriving."""
