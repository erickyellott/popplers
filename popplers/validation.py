"""Validation: fields and schemas that turn raw input into clean plain data.

A field checks and cleans one value. Every field has two methods.
`validate(value)` checks a Python value that should already have the right
type. `parse(text)` converts text first, then validates it. The Router calls
`parse` for URL segments, so any field works as a route type.

A schema is a set of named fields. A Schema validates decoded JSON, calling
each field's `validate`, so types are strict: a number field must get a
number. A QueryParamSchema validates query params, which are always text, so
it calls each field's `parse`. Either returns a plain dict or raises a 422
ValidationError listing every field that failed.

To write your own field, subclass the field for your type and override
`validate`, calling `super().validate` first. Only a brand-new text format
needs `parse`.
"""

import datetime
import math
import re
import uuid

from popplers.errors import ValidationError

MISSING = object()


class Field:
    """Base class for fields: one value, checked and cleaned.

    Two methods, one per kind of input:

    - `validate(value)` takes a Python value that should already have the
      right type, checks the type and any rules, and returns the clean value.
    - `parse(text)` takes text, as from a query string or a URL segment,
      converts it, and passes the result to `validate`.

    To add a rule to an existing type, subclass that type's field, override
    `validate`, and call `super().validate` first; `parse` is inherited.
    Subclass Field directly only for a new type with its own text format,
    and write both methods. A field is required unless it has a default or
    `required=False`. `nullable=True` accepts None (JSON null).

    Example:

        class EvenIntField(IntField):
            def validate(self, value):
                value = super().validate(value)
                if value % 2:
                    raise ValidationError("Must be even")
                return value

        EvenIntField().validate(4)   # 4
        EvenIntField().parse("3")    # raises ValidationError("Must be even")
    """

    # Whether this field holds structure (an object or a list), so its errors
    # use the full {object_errors, field_errors} shape.
    structured = False

    def __init__(self, required=True, default=MISSING, nullable=False):
        self.required = required and default is MISSING
        self.default = default
        self.nullable = nullable

    def validate(self, value):
        """Check a Python value and return it clean."""
        return value

    def parse(self, text):
        """Convert text to a value, then validate it."""
        return self.validate(text)

    def dump(self, value):
        """Shape a value for a response. Most values go out as they are;
        structured fields shape what's inside them.
        """
        return value

    def json_schema(self):
        """This field as JSON Schema, for API docs such as OpenAPI.

        Example:

            StrField(max_length=500).json_schema()
            # {"type": "string", "maxLength": 500}
        """
        schema = self.type_schema()
        if self.default is not MISSING and isinstance(self.default, (str, int, float, bool, list, type(None))):
            schema["default"] = self.default
        if self.nullable:
            schema = {"anyOf": [schema, {"type": "null"}]}

        return schema

    def type_schema(self):
        """The JSON Schema for this field's type and rules, without null.
        Each field type overrides it.
        """
        return {}


class StrField(Field):
    """A string. Stripped of surrounding whitespace unless strip=False.

    Example:

        recipient = StrField(max_length=100)
        code = StrField(pattern=r"[A-Z]{3}")
    """

    def __init__(self, min_length=None, max_length=None, pattern=None, strip=True, **kwargs):
        super().__init__(**kwargs)
        self.min_length = min_length
        self.max_length = max_length
        self.pattern = re.compile(pattern) if pattern else None
        self.strip = strip

    def validate(self, value):
        if not isinstance(value, str):
            raise ValidationError("Must be a string")

        if self.strip:
            value = value.strip()

        problems = []
        if self.min_length is not None and len(value) < self.min_length:
            if self.min_length == 1:
                problems.append("May not be empty")
            else:
                problems.append(f"Must be at least {self.min_length} characters")
        if self.max_length is not None and len(value) > self.max_length:
            problems.append(f"Must be at most {self.max_length} characters")
        if self.pattern is not None and not self.pattern.fullmatch(value):
            problems.append(f"Must match {self.pattern.pattern}")

        if problems:
            raise ValidationError(problems)

        return value

    def type_schema(self):
        schema = {"type": "string"}
        if self.min_length is not None:
            schema["minLength"] = self.min_length
        if self.max_length is not None:
            schema["maxLength"] = self.max_length
        if self.pattern:
            schema["pattern"] = self.pattern.pattern

        return schema


class NumberField(Field):
    """Shared min/max rules for Int and Float."""

    def __init__(self, min=None, max=None, **kwargs):
        super().__init__(**kwargs)
        self.min = min
        self.max = max

    def check_range(self, value):
        if self.min is not None and value < self.min:
            raise ValidationError(f"Must be >= {self.min}")
        if self.max is not None and value > self.max:
            raise ValidationError(f"Must be <= {self.max}")

        return value

    def range_schema(self, schema):
        """Add this field's min and max to a number schema."""
        if self.min is not None:
            schema["minimum"] = self.min
        if self.max is not None:
            schema["maximum"] = self.max

        return schema


INT_REGEX = re.compile(r"-?[0-9]+")  # 42, -7
FLOAT_REGEX = re.compile(r"-?([0-9]+(\.[0-9]+)?|\.[0-9]+)")  # 12.5, -3, .5


class IntField(NumberField):
    """A whole number.

    Example:

        page = IntField(min=1, default=1)
    """

    def validate(self, value):
        # bool is a subclass of int in Python, but True isn't a number here.
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValidationError("Must be an integer")

        return self.check_range(value)

    def parse(self, text):
        text = text.strip()
        if not INT_REGEX.fullmatch(text):
            raise ValidationError("Must be an integer")

        return self.validate(int(text))

    def type_schema(self):
        return self.range_schema({"type": "integer"})


class PositiveIntField(IntField):
    """A whole number, 1 or more. The built-in `int` route type.

    Example:

        shipment_id = PositiveIntField()
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("min", 1)
        super().__init__(**kwargs)


class FloatField(NumberField):
    """A number. Accepts ints too, and returns a float.

    Example:

        weight_kg = FloatField(min=0)
    """

    def validate(self, value):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValidationError("Must be a number")
        if not math.isfinite(value):
            raise ValidationError("Must be a number")

        return self.check_range(float(value))

    def parse(self, text):
        text = text.strip()
        if not FLOAT_REGEX.fullmatch(text):
            raise ValidationError("Must be a number")

        return self.validate(float(text))

    def type_schema(self):
        return self.range_schema({"type": "number"})


class BoolField(Field):
    """True or false. As text: true/false or 1/0, any case.

    Example:

        fragile = BoolField(default=False)
    """

    def validate(self, value):
        if not isinstance(value, bool):
            raise ValidationError("Must be true or false")

        return value

    def parse(self, text):
        match text.strip().lower():
            case "true" | "1":
                return True
            case "false" | "0":
                return False
            case _:
                raise ValidationError("Must be true or false")

    def type_schema(self):
        return {"type": "boolean"}


class UUIDField(Field):
    """A UUIDField, returned as a uuid.UUID. Takes a UUID string or a uuid.UUID.

    Example:

        tracking = UUIDField()
    """

    def validate(self, value):
        if isinstance(value, uuid.UUID):
            return value
        if not isinstance(value, str):
            raise ValidationError("Must be a UUID")

        try:
            return uuid.UUID(value)
        except ValueError:
            raise ValidationError("Must be a UUID") from None

    def type_schema(self):
        return {"type": "string", "format": "uuid"}


class DateTimeField(Field):
    """A date and time. Accepts a datetime, or ISO 8601 text such as
    "3000-01-01T00:00:00+00:00", and returns a datetime.

    Example:

        created_at = DateTimeField()
    """

    def validate(self, value):
        if isinstance(value, datetime.datetime):
            return value

        if isinstance(value, str):
            return self.parse(value)

        raise ValidationError("Must be a date and time")

    def parse(self, text):
        try:
            return datetime.datetime.fromisoformat(text)
        except ValueError:
            raise ValidationError("Must be an ISO 8601 date and time") from None

    def type_schema(self):
        return {"type": "string", "format": "date-time"}


class DateField(Field):
    """A calendar date, with no time. Accepts a date, or ISO 8601 text such
    as "3000-01-01", and returns a date. A datetime is refused, so a time
    is never silently dropped.

    Example:

        delivered_on = DateField()
    """

    def validate(self, value):
        if isinstance(value, datetime.datetime):
            raise ValidationError("Must be a date without a time")

        if isinstance(value, datetime.date):
            return value

        if isinstance(value, str):
            return self.parse(value)

        raise ValidationError("Must be a date")

    def parse(self, text):
        try:
            return datetime.date.fromisoformat(text)
        except ValueError:
            raise ValidationError("Must be an ISO 8601 date, like 3000-01-01") from None

    def type_schema(self):
        return {"type": "string", "format": "date"}


class ChoiceField(Field):
    """One of a fixed set of values.

    Example:

        status = ChoiceField(["pending", "in_transit", "delivered", "lost"])
    """

    def __init__(self, choices, **kwargs):
        super().__init__(**kwargs)
        self.choices = list(choices)

    def validate(self, value):
        if value not in self.choices:
            options = ", ".join(str(choice) for choice in self.choices)
            raise ValidationError(f"Must be one of: {options}")

        return value

    def type_schema(self):
        return {"enum": self.choices}


class ListField(Field):
    """A list of values, each validated by `item`.

    `parse` takes a list of strings, such as every value getlist returns for
    a query param, and parses each one.

    Example:

        status = ListField(ChoiceField(STATUSES), required=False)
        tags = ListField(StrField(max_length=20), max_length=10)
    """

    structured = True

    def __init__(self, item, min_length=None, max_length=None, **kwargs):
        super().__init__(**kwargs)
        self.item = item
        self.min_length = min_length
        self.max_length = max_length

    def validate(self, value):
        if not isinstance(value, list):
            raise ValidationError("Must be a list")

        return self.each(self.item.validate, value)

    def parse(self, texts):
        return self.each(self.item.parse, texts)

    def each(self, method, items):
        """Validate every item, collecting errors by index, then the length."""
        values, item_errors = [], {}
        for index, item in enumerate(items):
            if item is None:
                if self.item.nullable:
                    values.append(None)
                else:
                    item_errors[str(index)] = ValidationError("May not be null").for_field(self.item)
                continue

            try:
                values.append(method(item))
            except ValidationError as error:
                item_errors[str(index)] = error.for_field(self.item)

        problems = []
        if self.min_length is not None and len(items) < self.min_length:
            problems.append(f"Must have at least {self.min_length} items")
        if self.max_length is not None and len(items) > self.max_length:
            problems.append(f"Must have at most {self.max_length} items")

        if problems or item_errors:
            raise ValidationError(problems, field_errors=item_errors)

        return values

    def dump(self, value):
        if value is None:
            return None

        return [self.item.dump(item) for item in value]

    def type_schema(self):
        schema = {"type": "array", "items": self.item.json_schema()}
        if self.min_length is not None:
            schema["minItems"] = self.min_length
        if self.max_length is not None:
            schema["maxItems"] = self.max_length

        return schema


class Schema(Field):
    """Validates a JSON object against declared fields.

    Declare fields as class attributes, then call `validate` with decoded
    JSON. Each field's `validate` runs, so types are strict: "12.5" fails a
    Float field. It returns a plain dict of clean values, or raises a 422
    ValidationError with every failing field. Unknown keys are ignored.

    A schema instance is a field too, for a nested object, with the usual
    field options: `customer = CustomerSchema()`, `crew =
    CrewSchema(nullable=True)`, `items = ListField(ItemSchema())`. A schema
    class nested inside another is just a class, not a field, until an
    instance of it is assigned.

    For each field, after its built-in checks, a `validate_<field>(value)`
    method runs if you define one; it returns the final value. Once every
    field passes, `validate_all(data)` runs for rules across fields and
    returns the final dict.

    An optional field that wasn't sent is left out of the result, unless it
    has a default.

    A subclass can leave inherited fields out with `exclude`, a list of
    names; a name the schema doesn't have raises TypeError.

    Example:

        class CreateShipmentSchema(Schema):
            recipient = StrField(max_length=100)
            destination = StrField()
            weight_kg = FloatField(min=0)

            def validate_all(self, data):
                if data["destination"] == "Omicron Persei 8" and data["weight_kg"] > 500:
                    raise ValidationError({"weight_kg": "Too heavy for Omicron Persei 8"})
                return data

        payload = self.parse_json(await request.body())
        data = CreateShipmentSchema.validate(payload)
    """

    structured = True
    fields = {}
    exclude = []

    def __init_subclass__(cls):
        super().__init_subclass__()

        # Collect Field attributes, including inherited ones, in order.
        fields = {}
        for klass in reversed(cls.__mro__):
            for name, value in vars(klass).items():
                if isinstance(value, Field):
                    fields[name] = value

        for name in cls.excluded_fields():
            if name not in fields:
                raise TypeError(f"{cls.__name__}.exclude: no field {name!r}")
            del fields[name]

        cls.fields = fields

    @classmethod
    def excluded_fields(cls):
        """The inherited fields `exclude` names, which this schema leaves
        out.
        """
        return cls.exclude

    @classmethod
    def validate(cls, data):
        """Validate decoded JSON. Returns a clean dict or raises a 422."""
        if not isinstance(data, dict):
            raise ValidationError("Must be a JSON object")

        values = {}
        for name, field in cls.fields.items():
            if name in data:
                values[name] = (True, data[name])
            else:
                values[name] = (False, None)

        return cls().run(values, as_text=False)

    @classmethod
    def dump(cls, data):
        """Shape data for a response: only the declared fields, each shaped
        by its field. Anything else in `data` stays on the server.

        `data` is a dict or a popplers.pg.Row. A required field that's
        missing raises KeyError: the schema and the query disagree, which is
        a bug, not bad input.

        Example:

            class PlanetSchema(Schema):
                id = IntField()
                name = StrField()

            PlanetSchema.dump({"id": 1, "name": "Earth", "secret": "..."})
            # {"id": 1, "name": "Earth"}
        """
        if data is None:
            return None

        result = {}
        for name, field in cls.fields.items():
            if name in data:
                result[name] = field.dump(data[name])
            elif field.required:
                raise KeyError(f"{cls.__name__}.dump: no {name!r} in the data")

        return result

    def parse(self, text):
        raise TypeError("A nested object can't be parsed from text")

    def type_schema(self):
        """This schema as a JSON Schema object. Call `json_schema()` on an
        instance, `ShipmentSchema().json_schema()`, to get it with the field
        options, like nullable, applied.
        """
        return {
            "type": "object",
            "properties": {name: field.json_schema() for name, field in self.fields.items()},
            "required": [name for name, field in self.fields.items() if field.required],
        }

    def run(self, values, as_text):
        """Validate each field, then the whole. `values` maps name to
        (present, raw).
        """
        data, field_errors = {}, {}
        for name, field in self.fields.items():
            present, raw = values[name]
            try:
                value = self.validate_field(name, field, present, raw, as_text)
            except ValidationError as error:
                field_errors[name] = error.for_field(field)
                continue

            if value is not MISSING:
                data[name] = value

        if field_errors:
            raise ValidationError(field_errors=field_errors)

        return self.validate_all(data)

    def validate_field(self, name, field, present, raw, as_text):
        """One field: presence, null, validate or parse, then the hook."""
        if not present:
            if field.default is not MISSING:
                return field.default
            if field.required:
                raise ValidationError("Required")
            return MISSING

        if raw is None:
            if not field.nullable:
                raise ValidationError("May not be null")
            value = None
        elif as_text:
            value = field.parse(raw)
        else:
            value = field.validate(raw)

        hook = getattr(self, f"validate_{name}", None)
        if hook:
            value = hook(value)

        return value

    def validate_all(self, data):
        """Rules across fields. Runs once every field passes. Returns the
        final dict; override it to check or change the data as a whole.
        """
        return data


class QueryParamSchema(Schema):
    """Validates query params, parsing their text values.

    The same fields as Schema, but values arrive as text, so each field's
    `parse` runs: "20" becomes 20.0 for a Float field. List fields read every value with getlist, so
    `?status=pending,lost` and `?status=pending&status=lost` both work.
    Nested fields aren't allowed, since query strings are flat.

    Example:

        class ShipmentFiltersSchema(QueryParamSchema):
            q = StrField(required=False)
            status = ListField(ChoiceField(STATUSES), required=False)
            max_weight = FloatField(min=0, required=False)

        filters = ShipmentFiltersSchema.validate(request.query_params)
    """

    def __init_subclass__(cls):
        super().__init_subclass__()

        for name, field in cls.fields.items():
            if isinstance(field, Schema):
                raise TypeError(f"{cls.__name__}.{name}: query params can't be nested")

    @classmethod
    def validate(cls, params):
        """Validate query params. Returns a clean dict or raises a 422."""
        values = {}
        for name, field in cls.fields.items():
            if isinstance(field, ListField):
                items = params.getlist(name)
                values[name] = (bool(items), items)
            else:
                raw = params.get(name)
                values[name] = (raw is not None, raw)

        return cls().run(values, as_text=True)


class ListSchema(QueryParamSchema):
    """Query params for a paginated, sortable list.

    Adds three fields to the ones you declare: `page` (from 1), `page_size`
    (up to `max_page_size`), and `sort`, a comma list of `sortable` columns,
    each optionally prefixed with `-` for descending. Pair it with
    `Database.fetch_page`, or splat it into a query function's keyword
    arguments.

    Example:

        class ShipmentListSchema(ListSchema):
            sortable = ("created_at", "weight_kg", "recipient")
            default_sort = "-created_at"

            status = ListField(ChoiceField(STATUSES), default=None)

        params = ShipmentListSchema.validate(request.query_params)
        # ?sort=-weight_kg&page=2
        # {"status": None, "page": 2, "page_size": 100, "sort": ["-weight_kg"]}
    """

    sortable = ()
    default_sort = None
    default_page_size = 100
    max_page_size = 10000

    def __init_subclass__(cls):
        cls.page = IntField(min=1, default=1)
        cls.page_size = IntField(min=1, max=cls.max_page_size, default=cls.default_page_size)
        if cls.sortable:
            choices = [*cls.sortable, *(f"-{column}" for column in cls.sortable)]
            default = [cls.default_sort] if cls.default_sort else []
            cls.sort = ListField(ChoiceField(choices), default=default)

        super().__init_subclass__()


class PageSchema(Schema):
    """A page of results, as Database.fetch_page returns them: `items`,
    plus the numbers to page through them. Set `item_schema` to the schema
    for each item, and `exclude` to leave fields out of every item, like
    details only a single object has.

    Example:

        class StaffPageSchema(PageSchema):
            item_schema = StaffSchema
            exclude = ["crews"]

        StaffPageSchema.dump(page)
        # {"items": [...], "page": 2, "page_size": 100, "total_items": 8, "total_pages": 1}
    """

    item_schema = None

    page = IntField()
    page_size = IntField()
    total_items = IntField()
    total_pages = IntField()

    def __init_subclass__(cls):
        if cls.item_schema is None:
            raise TypeError(f"{cls.__name__}: set item_schema")

        item_schema = cls.item_schema
        if cls.exclude:
            # The item schema minus the excluded fields, as its own class.
            item_schema = type(item_schema.__name__, (item_schema,), {"exclude": cls.exclude})

        cls.items = ListField(item_schema())
        super().__init_subclass__()

        # Items first, as fetch_page returns them.
        cls.fields = {"items": cls.fields.pop("items"), **cls.fields}

    @classmethod
    def excluded_fields(cls):
        # A page's `exclude` is for its items, not its own fields.
        return []
