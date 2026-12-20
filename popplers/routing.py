"""Route tables: compile (path, method, handler) entries once, match paths
per request.

Pattern syntax: `/shipments/:id(int)`. A bare `:name` is a str segment.
`:name(...)` is a route type if the parentheses hold exactly a type name,
otherwise a regex. Every param matches one path segment, except `path`, which
takes the rest of the URL and must come last.

A route type is any object with a `parse(segment)` method that returns the
value or raises ValueError, which every field in popplers.validation has.
The built-ins are in TYPES; pass more to Router.
"""

import re._parser

import popplers.validation
from popplers.core import METHODS


TYPES = {
    "str": popplers.validation.StrField(min_length=1, strip=False),
    "int": popplers.validation.PositiveIntField(),
    "float": popplers.validation.FloatField(),
    "slug": popplers.validation.StrField(pattern=r"[-a-zA-Z0-9_]+", strip=False),
    "uuid": popplers.validation.UUIDField(),
    "path": None,  # handled specially: the rest of the URL
}


class Param:
    """A param segment in a parsed pattern, such as `:id(int)`."""

    def __init__(self, name, converter, is_path=False):
        self.name = name
        self.converter = converter
        self.is_path = is_path


class Router:
    """The route table: matches request paths and methods to handlers.

    Takes a list of (pattern, method, handler) entries, and optionally extra
    route types by name. One handler per path and method. Your types are
    added to the built-ins, and win if a name clashes. Static paths are a
    dict lookup; routes with params are tried in the order their paths
    first appear.

    Checks the table as it's built: an unknown method, a handler with no
    method for the verb it's routed to, or the same path and method twice
    all raise.

    Example:

        routes = [
            ("/shipments/:id(int)", "GET", ShipmentRetrieveHandler),
            ("/shipments/:id(int)", "PUT", ShipmentUpdateHandler),
            ("/planets/:name(planet)", "GET", PlanetRetrieveHandler),
        ]
        types = {"planet": PlanetType()}
        router = Router(routes=routes, types=types)

        router.match("/shipments/42")  # (Route("/shipments/:id(int)"), {"id": 42})
    """

    def __init__(self, routes, types=None):
        self.types = {**TYPES, **(types or {})}
        self.routes = []
        self._static = {}
        self._dynamic = []

        by_pattern = {}
        for pattern, method, handler in routes:
            route = by_pattern.get(pattern)
            if not route:
                route = Route(pattern=pattern, types=self.types)
                by_pattern[pattern] = route
                self.routes.append(route)
                if route.is_static:
                    self._static[pattern] = route
                else:
                    self._dynamic.append(route)

            route.add(method=method, handler=handler)

    def match(self, path):
        """Return (route, params) for `path`, or None. The route has the
        handler for each method.

        Static paths are checked first, so `/users/me` beats `/users/:id`.
        """
        route = self._static.get(path)
        if route:
            return route, {}

        parts = path.split("/")[1:]
        for route in self._dynamic:
            params = route.match(parts)
            if params is not None:
                return route, params

        return None


class Route:
    """One route pattern, parsed into segments, and its handler for each
    method.
    """

    def __init__(self, pattern, types):
        self.pattern = pattern
        self.handlers = {}
        self.segments = parse_pattern(pattern, types)
        self.is_static = all(isinstance(s, str) for s in self.segments)

    def __repr__(self):
        return f"Route({self.pattern!r})"

    def add(self, method, handler):
        """Route `method` on this path to `handler`."""
        if method not in METHODS:
            raise ValueError(f"{self.pattern}: unknown method {method!r}")

        if method in self.handlers:
            raise ValueError(f"{self.pattern}: {method} registered twice")

        if not callable(getattr(handler, method.lower(), None)):
            raise TypeError(f"{self.pattern}: {handler.__name__} has no {method.lower()} method for {method}")

        self.handlers[method] = handler

    def handler_for(self, method):
        """The handler for `method`, or None. HEAD falls back to GET's."""
        if method == "HEAD" and "HEAD" not in self.handlers:
            return self.handlers.get("GET")

        return self.handlers.get(method)

    def allowed_methods(self):
        """The methods this path answers, for a 405's Allow header."""
        methods = set(self.handlers)
        if "GET" in methods:
            methods.add("HEAD")

        return [method for method in METHODS if method in methods]

    def match(self, parts):
        """Return converted params if `parts` matches this route, else None.

        `parts` is the request path split on "/", without the leading "".
        """
        segments = self.segments
        last = segments[-1] if segments else None
        if isinstance(last, Param) and last.is_path:
            if len(parts) < len(segments):
                return None
        elif len(parts) != len(segments):
            return None

        params = {}
        for i, segment in enumerate(segments):
            if isinstance(segment, str):
                if parts[i] != segment:
                    return None
            elif segment.is_path:
                rest = parts[i:]
                # No empty, "." or ".." segments: closes the common path
                # traversal mistake when `rest` reaches the filesystem.
                if any(p in ("", ".", "..") for p in rest):
                    return None

                params[segment.name] = "/".join(rest)
            else:
                try:
                    params[segment.name] = segment.converter.parse(parts[i])
                except ValueError:
                    return None

        return params


def parse_pattern(pattern, types):
    """Parse a route pattern into segments.

    Literal text becomes a str and each param a Param. Raises ValueError for
    a bad pattern.

    Example:

        parse_pattern("/shipments/:id(int)", TYPES)  # ["shipments", Param(...)]
    """
    if not pattern.startswith("/"):
        raise ValueError(f"{pattern}: must start with /")

    if pattern == "/":
        return []

    segments, names = [], set()
    for raw in split_segments(pattern[1:], pattern):
        if not raw.startswith(":"):
            segments.append(raw)
            continue

        name, spec = split_param(raw, pattern)
        if name in names:
            raise ValueError(f"{pattern}: param {name!r} appears twice")
        names.add(name)

        if not spec:
            segments.append(Param(name=name, converter=types["str"]))
        elif spec in types and types[spec] is None:
            segments.append(Param(name=name, converter=None, is_path=True))
        elif spec in types:
            segments.append(Param(name=name, converter=types[spec]))
        else:
            segments.append(Param(name=name, converter=regex_converter(spec, pattern)))

    for segment in segments[:-1]:
        if isinstance(segment, Param) and segment.is_path:
            raise ValueError(f"{pattern}: a path param must be last")

    return segments


def split_segments(text, pattern):
    """Split a pattern on "/", ignoring slashes inside parentheses.

    That way a regex containing "/" isn't cut in half.
    """
    segments, current, depth, i = [], [], 0, 0
    while i < len(text):
        char = text[i]
        if char == "\\" and depth:
            current.append(text[i : i + 2])
            i += 2
            continue

        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                raise ValueError(f"{pattern}: unbalanced )")
        elif char == "/" and depth == 0:
            segments.append("".join(current))
            current = []
            i += 1
            continue
        current.append(char)
        i += 1

    if depth:
        raise ValueError(f"{pattern}: unbalanced (")

    segments.append("".join(current))
    return segments


PARAM_NAME = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")


def split_param(raw, pattern):
    """Split a `:name(spec)` segment into (name, spec). spec is None if bare."""
    match = PARAM_NAME.match(raw)
    if not match:
        raise ValueError(f"{pattern}: bad param {raw!r}")

    name, rest = match.group(1), raw[match.end():]
    if not rest:
        return name, None

    if not (rest.startswith("(") and rest.endswith(")")):
        raise ValueError(f"{pattern}: param {raw!r} must be :name or :name(...)")

    spec = rest[1:-1]
    if not spec:
        raise ValueError(f"{pattern}: empty () in {raw!r}")

    return name, spec


def regex_converter(regex, pattern):
    """Build a route type from a param's regex, rejecting unsafe ones."""
    try:
        parsed = re._parser.parse(regex)
    except re.error as e:
        raise ValueError(f"{pattern}: invalid regex {regex!r}: {e}") from None

    problem = find_unsafe(parsed)
    if problem:
        raise ValueError(f"{pattern}: unsafe regex {regex!r}: {problem}")

    return popplers.validation.StrField(pattern=regex, strip=False)


REPEATS = {
    re._parser.MAX_REPEAT,
    re._parser.MIN_REPEAT,
    re._parser.POSSESSIVE_REPEAT,
}


def find_unsafe(items, inside_repeat=False):
    """Return why a parsed regex is unsafe, or None.

    Rejects shapes that backtrack catastrophically or never belong in a URL
    segment: nested repeats like (a+)+, backreferences, and lookarounds. It's
    a heuristic that catches the classic ReDoS patterns, not all of them.
    """
    for op, av in items:
        if op in REPEATS:
            _, high, sub = av
            unbounded = high > 1
            if inside_repeat and unbounded:
                return "nested repeat"

            problem = find_unsafe(sub, inside_repeat or unbounded)
            if problem:
                return problem
        elif op in (re._parser.GROUPREF, re._parser.GROUPREF_EXISTS):
            return "backreference"
        elif op in (re._parser.ASSERT, re._parser.ASSERT_NOT):
            return "lookaround"
        elif op == re._parser.SUBPATTERN:
            problem = find_unsafe(av[-1], inside_repeat)
            if problem:
                return problem
        elif op == re._parser.BRANCH:
            for branch in av[1]:
                problem = find_unsafe(branch, inside_repeat)
                if problem:
                    return problem
        elif op == re._parser.ATOMIC_GROUP:
            problem = find_unsafe(av, inside_repeat)
            if problem:
                return problem

    return None
