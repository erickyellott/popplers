"""Path params and rows, query params, headers, and cookies."""

from urllib.parse import parse_qsl

from popplers.errors import HTTPError


class AttrDict(dict):
    """A dict whose keys can also be read as attributes. Database rows and
    path params are AttrDicts.

    Still a dict, so `row["email"]`, `{**row}`, and JSON all work as usual.
    A key named like a dict method (`items`, `keys`, `get`) is only
    reachable with brackets: the method wins. A missing key raises
    AttributeError, so a typo fails loudly instead of returning None.

    Example:

        row = await self.db.fetch_one("SELECT id, email FROM account WHERE id = 1")
        row.email                # "leela@planetexpress.com"
        row["email"]             # the same

        # route "/shipments/:id(int)", request /shipments/42
        request.path_params.id   # 42
    """

    def __getattr__(self, name):
        # Only called when normal lookup fails, so dict methods come first.
        try:
            return self[name]
        except KeyError:
            raise AttributeError(f"No {name!r}") from None


class MultiValue:
    """A read-only, ordered map where keys can repeat.

    Stores (key, value) pairs in arrival order. Read with get(); there's no
    [] access. The base for QueryParams, Headers, and Cookies.
    """

    label = "value"

    def __init__(self, pairs=()):
        self._pairs = [(self.normalize_key(k), v) for k, v in pairs]

    def get(self, key, default=None, required=False):
        """Return the first value for `key`.

        Returns `default` when the key is missing, or raises a 400 HTTPError
        with required=True. The value comes back exactly as sent, with no
        splitting or stripping.

        Example:

            params.get("page")                 # "2", or None
            params.get("page", "1")            # "1" if missing
            params.get("page", required=True)  # 400 if missing
        """
        if required and default is not None:
            raise TypeError("get() takes a default or required=True, not both")

        key = self.normalize_key(key)
        for k, v in self._pairs:
            if k == key:
                return v

        if required:
            raise self.missing_error(key)

        return default

    def keys(self):
        """Each distinct key once, in arrival order."""
        return list(dict.fromkeys(k for k, _ in self._pairs))

    def normalize_key(self, key):
        """Normalize a key before storing or looking it up. Unchanged here."""
        return key

    def missing_error(self, key):
        """The 400 HTTPError for a required key that's missing."""
        return HTTPError(status_code=400, developer_message=f"Missing {self.label} {key!r}")

    def __contains__(self, key):
        key = self.normalize_key(key)
        return any(k == key for k, _ in self._pairs)

    def __repr__(self):
        return f"{type(self).__name__}({self._pairs!r})"


class ListValues(MultiValue):
    """A MultiValue that adds getlist()."""

    def getlist(self, key, required=False, split=True, strip=True):
        """Return every value for `key` as a list.

        Splits on commas, flattens repeated keys, strips whitespace, and drops
        empty items. Turn splitting or stripping off per call. Returns [] when
        the key is missing, or raises a 400 HTTPError with required=True.

        Example:

            # ?ids=1,2&ids=3
            params.getlist("ids")               # ["1", "2", "3"]
            params.getlist("ids", split=False)  # ["1,2", "3"]
        """
        key = self.normalize_key(key)
        items = []
        for k, v in self._pairs:
            if k == key:
                items.extend(self.split_value(v) if split else [v])

        if strip:
            items = [item.strip() for item in items]
        items = [item for item in items if item]

        if required and not items:
            raise self.missing_error(key)

        return items

    def split_value(self, value):
        """Split one value into list items, on commas."""
        return value.split(",")


class QueryParams(ListValues):
    """The query string, as `request.query_params`.

    Values are always strings. Blank values are kept: ?q= and ?flag both give
    "".

    Example:

        # GET /shipments?q=lrrr&status=pending,lost
        request.query_params.get("q")           # "lrrr"
        request.query_params.getlist("status")  # ["pending", "lost"]
    """

    label = "query param"

    @classmethod
    def from_query_string(cls, query_string):
        """Parse a raw ASGI query string."""
        text = query_string.decode("utf-8", "replace")
        pairs = parse_qsl(text, keep_blank_values=True, errors="replace")
        return cls(pairs=pairs)


class Headers(ListValues):
    """HTTP headers, as `request.headers` and `response.headers`.

    Names are case-insensitive. getlist() splits on commas outside quoted
    strings, since that's how HTTP lists headers like Accept.

    set, append, and delete change them. Request headers arrive locked, since
    they're what the client sent; response headers lock once the response
    starts sending. Changing locked headers raises RuntimeError.

    Example:

        request.headers.get("Content-Type")  # same as "content-type"
        request.headers.getlist("accept")    # ["text/html", "*/*"]

        response.headers.set("cache-control", "no-store")
        response.headers.append("vary", "accept")
        response.headers.delete("vary")
    """

    label = "header"

    def __init__(self, pairs=()):
        if isinstance(pairs, dict):
            pairs = pairs.items()

        self._locked = False
        self._pairs = []
        for key, value in pairs:
            self.append(key, value)

    @classmethod
    def from_asgi(cls, raw_headers):
        """Build locked headers from ASGI's list of (name, value) byte pairs."""
        # ASGI lowercases names; values are latin-1 per the spec.
        pairs = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in raw_headers]
        headers = cls(pairs=pairs)
        headers.lock()

        return headers

    def set(self, key, value):
        """Replace every value for `key` with one value."""
        self.delete(key)
        self.append(key, value)

    def append(self, key, value):
        """Add another value for `key`, keeping any existing ones."""
        self.check_unlocked()

        key, value = self.normalize_key(str(key)), str(value)

        # A newline here would let a value inject extra headers.
        if any(c in key + value for c in "\r\n"):
            raise ValueError(f"Header can't contain a newline: {key!r}")

        self._pairs.append((key, value))

    def delete(self, key):
        """Remove every value for `key`."""
        self.check_unlocked()

        key = self.normalize_key(key)
        self._pairs = [(k, v) for k, v in self._pairs if k != key]

    def items(self):
        """Every (key, value) pair, in order."""
        return list(self._pairs)

    def lock(self):
        """Refuse any further changes."""
        self._locked = True

    def check_unlocked(self):
        """Raise RuntimeError if the headers are locked."""
        if self._locked:
            raise RuntimeError("Headers are locked")

    def raw(self):
        """The pairs as latin-1 bytes, the way ASGI wants them."""
        return [(k.encode("latin-1"), v.encode("latin-1")) for k, v in self._pairs]

    def normalize_key(self, key):
        """Lowercase the name, so lookups are case-insensitive."""
        return key.lower()

    def split_value(self, value):
        """Split on commas outside quoted strings."""
        items, current = [], []
        in_quotes = escaped = False
        for char in value:
            if escaped:
                escaped = False
            elif char == "\\" and in_quotes:
                escaped = True
            elif char == '"':
                in_quotes = not in_quotes
            elif char == "," and not in_quotes:
                items.append("".join(current))
                current = []
                continue
            current.append(char)
        items.append("".join(current))

        return items


class Cookies(MultiValue):
    """The request cookies, as `request.cookies`.

    Parsed from the Cookie header. Names are case-sensitive. There's get()
    but no getlist(), since cookie names don't meaningfully repeat.

    Example:

        request.cookies.get("session")
        request.cookies.get("session", required=True)  # 400 if missing
    """

    label = "cookie"

    @classmethod
    def from_header(cls, header):
        """Parse a Cookie header value."""
        pairs = []
        for part in (header or "").split(";"):
            name, sep, value = part.partition("=")
            name, value = name.strip(), value.strip()
            if not sep or not name:
                continue

            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]

            pairs.append((name, value))

        return cls(pairs=pairs)
