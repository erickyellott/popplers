"""Auth: who's asking (authentication) and what they may do (authorization).

No tables. Which account a token or password belongs to, which roles it
has, and which rows it may see are up to your app. This module has the
pieces, and Account, the small contract they share.

Authentication: read credentials from a request, make and hash tokens, and
hash and check passwords. Store only hashes, look them up in a base class's
`before`, and raise a 401 if the credentials are missing or wrong.

    token = bearer_token(request)       # from Authorization: Bearer, or None
    token_hash = hash_token(token)      # look this up, never the token
    username, password = basic_credentials(request)
    ok = await verify_password(password, stored_hash)

Authorization: handlers check permissions, never roles. A permission is a
verb on a kind of thing, like "shipment.update"; a Role is a named set of
them; a Policy is every role the app has, passed to the App. Code asks "may
they update shipments?", and which roles allow that is the policy's
business, changed without touching a handler. Raise a 403 if not.

    roles = policy.get_roles(["staff", "crew_manager"])  # [Role("staff"), Role("crew_manager")]
    account = Account(id=1, email="leela@planetexpress.com", roles=roles, is_active=True)
    account.can("shipment.update")                       # True: "shipment.*" covers it

Signing in with an identity provider (OIDC) needs a dependency, so it lives
in its own module, `popplers.oidc`.
"""

import asyncio
import base64
import binascii
import hashlib
import hmac
import secrets


# Authentication

def bearer_token(request):
    """The token from an `Authorization: Bearer <token>` header, or None."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer":
        return None

    return token.strip() or None


def new_token(prefix):
    """A new random token to give a user, once.

    The prefix names your app, like GitHub's "ghp_" or Stripe's "sk_live_":
    it makes your tokens recognizable in logs, and lets secret scanners flag
    a leaked one.

    Example:

        auth.new_token(prefix="pe_")  # "pe_Zn9VU..."
    """
    return prefix + secrets.token_urlsafe(32)


def hash_token(token):
    """The token's SHA-256 hash, to store and look up instead of the token.

    A leaked database then doesn't leak usable tokens. Tokens are long and
    random, so a fast hash is enough; passwords need a slow one.
    """
    return hashlib.sha256(token.encode()).hexdigest()


def basic_credentials(request):
    """(username, password) from an `Authorization: Basic` header, or None."""
    header = request.headers.get("authorization", "")
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return None

    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except binascii.Error, UnicodeDecodeError:
        return None

    username, sep, password = decoded.partition(":")
    if not sep:
        return None

    return username, password


# scrypt's cost settings: about 16 MB of memory and tens of milliseconds per
# hash, which makes guessing slow. Stored with each hash, so they can change.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1


async def hash_password(password):
    """Hash a password for storage, as "scrypt$n$r$p$salt$hash".

    Runs in a thread: scrypt is deliberately slow, and would otherwise block
    every other request while it works.
    """
    salt = secrets.token_bytes(16)
    digest = await asyncio.to_thread(
        hashlib.scrypt,
        password.encode(),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
    )

    parts = ["scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P), salt.hex(), digest.hex()]
    return "$".join(parts)


async def verify_password(password, stored):
    """Whether `password` matches a hash from hash_password.

    With no stored hash (an unknown user, say), it still does the work
    against a dummy hash and returns False, so the time taken doesn't reveal
    whether the user exists. An argon2id hash is checked by
    `popplers.argon2`, which needs the `argon2` extra.
    """
    if stored and stored.startswith("$argon2"):
        # Imported here, not at the top: the core has no dependencies, and
        # only apps that stored argon2id hashes need it.
        import popplers.argon2

        return await popplers.argon2.verify_password(password, stored)

    algorithm, n, r, p, salt, expected = (stored or DUMMY_HASH).split("$")
    if algorithm != "scrypt":
        return False

    digest = await asyncio.to_thread(
        hashlib.scrypt,
        password.encode(),
        salt=bytes.fromhex(salt),
        n=int(n),
        r=int(r),
        p=int(p),
    )

    # compare_digest takes the same time however many characters match.
    return bool(stored) and hmac.compare_digest(digest.hex(), expected)


DUMMY_HASH = "$".join([
    "scrypt", str(SCRYPT_N), str(SCRYPT_R), str(SCRYPT_P),
    "00" * 16, "00" * 64,
])


# Authorization

class Role:
    """A named set of permissions.

    A permission ending in ".*" grants everything under it ("shipment.*"
    grants "shipment.read"), and "*" grants everything.

    Example:

        staff = Role(
            name="staff",
            permissions={
                "shipment.*",
                "planet.read",
            },
        )
    """

    def __init__(self, name, permissions):
        self.name = name
        self.permissions = frozenset(permissions)

    def __repr__(self):
        return f"Role({self.name!r})"


class Policy:
    """Every role the app has, by name. Pass it to the App as `policy`.

    Example:

        policy = Policy(roles=[
            Role(
                name="owner",
                permissions={
                    "*",
                },
            ),
            Role(
                name="staff",
                permissions={
                    "shipment.*",
                    "planet.read",
                },
            ),
            Role(
                name="customer",
                permissions={
                    "shipment.read",
                },
            ),
        ])
        app = App(router=router, policy=policy)
    """

    def __init__(self, roles):
        self.roles = {role.name: role for role in roles}

    def get_roles(self, names):
        """The roles with these names. A name the policy doesn't have is
        skipped, so a typo or a stale role in the database grants nothing.
        """
        return [self.roles[name] for name in names if name in self.roles]


class Account:
    """Someone who can sign in: the small contract the auth helpers rely on.

    Not a table and not a model: your app loads the row however it likes and
    builds one, passing `roles` as Role objects from the policy. Holding the
    Roles themselves, it needs no policy to answer `can`. Subclass it to add
    what your app needs, like which customer an account belongs to.

    Example:

        roles = policy.get_roles(row.roles)  # ["staff", "crew_manager"] -> Roles
        account = Account(
            id=row.id,
            email=row.email,
            roles=roles,
            is_active=row.is_active,
        )
        account.permissions  # {"shipment.*", "crew.manage", ...}
        account.can("shipment.update")  # True: "shipment.*" covers it
    """

    def __init__(self, id, email, roles, is_active):
        self.id = id
        self.email = email
        self.roles = list(roles)
        self.is_active = is_active

        # Every permission of every role, together.
        self.permissions = set()
        for role in self.roles:
            self.permissions |= role.permissions

    def __repr__(self):
        return f"Account({self.email!r})"

    def can(self, permission):
        """Whether any of this account's roles grants `permission`."""
        return has_permission(self.permissions, permission)


def has_permission(granted, permission):
    """Whether a set of granted permissions includes `permission`,
    wildcards included.

    Example:

        has_permission({"shipment.*"}, "shipment.update")  # True
        has_permission({"shipment.read"}, "shipment.update")  # False
        has_permission({"*"}, "crew.manage")  # True
    """
    return any(grants(pattern, permission) for pattern in granted)


def grants(pattern, permission):
    """Whether one granted pattern covers `permission`.

    "shipment.read" covers only itself, "shipment.*" covers every
    "shipment." permission, and "*" covers everything.
    """
    if pattern == "*" or pattern == permission:
        return True

    return pattern.endswith(".*") and permission.startswith(pattern[:-1])
