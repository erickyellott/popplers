"""Who's signed in, and what they may do.

The Planet Express policy (its roles and their permissions), the Account
class, AuthedHandler (the base class for every handler that needs a
signed-in account), and the endpoints for signing in and managing your own
account: /login, /me, /me/password, and /tokens.
"""

import datetime

import popplers

import queries


# Who can do what. Handlers name the permission each verb needs; roles say
# who has it. "shipment.*" grants every shipment permission, and "*" grants
# everything. Roles combine: Leela is staff and crew_manager.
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
            "customer.read",
            "staff.read",
            "crew.read",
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


TOKEN_PREFIX = "pe_"


def account_disabled():
    """The 403 for a disabled account, whether it signed in by password or
    token.
    """
    return popplers.HTTPError(
        status_code=403,
        developer_message="Account disabled",
        user_message="This account has been disabled.",
    )


class AuthedHandler(popplers.rest.JSONHandler):
    """Base class for handlers that need a signed-in account, staff or
    customer.

    Takes an API token (`Authorization: Bearer pe_...`) or an email and
    password (`Authorization: Basic ...`) and sets `self.account`, or
    answers 401, or 403 if the account is disabled. Then `authorize` checks
    that the account has the permissions the handler requires, or answers
    403. Handlers that should be public, like /livez, just don't inherit it.

    Each subclass lists the permissions it requires in `permissions`; the
    account needs every one. An empty list means any signed-in account;
    leaving it unset (None) is a 403, so forgetting it denies access
    instead of granting it.
    """

    permissions = None

    async def before(self, request):
        await super().before(request)

        row = await self.authenticate(request)
        if not row:
            raise popplers.HTTPError(
                status_code=401,
                developer_message="Missing or invalid credentials",
                user_message="Please sign in.",
                headers={"www-authenticate": 'Bearer, Basic realm="Planet Express"'},
            )

        self.account = PlanetExpressAccount(
            id=row.id,
            email=row.email,
            roles=self.app.policy.get_roles(row.roles),
            is_active=row.is_active,
            staff_id=row.staff_id,
            customer_id=row.customer_id,
        )
        if not self.account.is_active:
            raise account_disabled()

        self.authorize(request)

    async def authenticate(self, request):
        """The account row the request's credentials belong to, or None."""
        if token := popplers.auth.bearer_token(request):
            return await account_for_token(self.db, token)

        if credentials := popplers.auth.basic_credentials(request):
            email, password = credentials
            return await account_for_password(self.db, email, password)

        return None

    def required_permissions(self, request):
        """The permissions this handler requires, or None if it lists none."""
        if isinstance(self.permissions, str):
            # A bare string would be checked letter by letter.
            raise TypeError(f"{type(self).__name__}.permissions must be a list, not a string")

        return self.permissions

    def authorize(self, request):
        """403 unless the account has every permission this handler
        requires.

        An empty list requires nothing beyond signing in. No list at all is
        a 403, so forgetting it denies access instead of granting it.
        """
        required = self.required_permissions(request)
        if required is None:
            raise popplers.HTTPError(
                status_code=403,
                developer_message=f"{type(self).__name__} lists no permissions",
                user_message="You don't have permission to do that.",
            )

        missing = [
            permission
            for permission in required
            if not self.account.can(permission)
        ]
        if missing:
            raise popplers.HTTPError(
                status_code=403,
                developer_message=f"Missing permissions: {', '.join(missing)}",
                user_message="You don't have permission to do that.",
            )

    def customer_scope(self):
        """Which customer's rows this account may see: None for staff, who
        see everything, or a customer's own id.

        Permissions say what an account may do; this says which rows. Every
        query on customer data takes it, so that limit lives in one place.
        An account that's neither gets a 403, never None: None means
        everything.
        """
        if self.account.staff_id:
            return None

        if self.account.customer_id:
            return self.account.customer_id

        raise popplers.HTTPError(
            status_code=403,
            developer_message=f"{self.account.email} is neither staff nor a customer",
            user_message="You don't have permission to do that.",
        )


class PlanetExpressAccount(popplers.auth.Account):
    """An Account, plus the staff or customer row pointing at it, if any.

    Those two ids are for scoping, which rows the account may see.
    Permissions come only from its roles.
    """

    def __init__(self, id, email, roles, is_active, staff_id, customer_id):
        super().__init__(id=id, email=email, roles=roles, is_active=is_active)
        self.staff_id = staff_id
        self.customer_id = customer_id


async def account_for_token(db, token):
    """The account row a live API token belongs to, or None."""
    return await queries.get_account_by_token(db, popplers.auth.hash_token(token))


async def account_for_password(db, email, password):
    """The account row if the password is right, else None. Records the
    sign-in in last_login_at.
    """
    account_id = await check_password(db, email, password)
    if not account_id:
        return None

    return await queries.record_login(db, account_id)


async def check_password(db, email, password):
    """The account's id if the password is right, else None.

    An unknown email takes as long as a wrong password, so the time taken
    doesn't reveal which emails have accounts.
    """
    login = await queries.get_password_hash(db, email)
    if not await popplers.auth.verify_password(password, login and login.password_hash):
        return None

    return login.id


class NewTokenSchema(popplers.validation.Schema):
    """A token just created. The only time the token itself is sent."""

    id = popplers.validation.IntField()
    name = popplers.validation.StrField()
    token = popplers.validation.StrField()
    expires_at = popplers.validation.DateTimeField(nullable=True)
    created_at = popplers.validation.DateTimeField()


class LoginHandler(popplers.rest.JSONHandler):
    """Trade an email and password for an API token that lasts 30 days.

    Public. A wrong password and an unknown email get the same 401, so it
    can't be used to find out which emails have accounts. A disabled account
    gets a 403, but only with the right password.
    """

    class BodySchema(popplers.validation.Schema):
        email = popplers.validation.StrField(min_length=1)
        password = popplers.validation.StrField(min_length=1, strip=False)

    body_schema = BodySchema
    response_schema = NewTokenSchema

    async def post(self, request):
        data = await self.body()

        account = await account_for_password(self.db, data["email"], data["password"])
        if not account:
            raise popplers.HTTPError(
                status_code=401,
                developer_message="Invalid email or password",
                user_message="That email and password don't match.",
            )

        if not account.is_active:
            raise account_disabled()

        token = popplers.auth.new_token(prefix=TOKEN_PREFIX)
        expires_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=30)
        created = await queries.create_token(
            self.db,
            account_id=account.id,
            name="Login",
            token_hash=popplers.auth.hash_token(token),
            expires_at=expires_at,
        )

        return self.respond({**created, "token": token}, status_code=201)


class MeRetrieveHandler(AuthedHandler):
    """Who you're signed in as, and what you may do."""

    class ResponseSchema(popplers.validation.Schema):
        id = popplers.validation.IntField()
        email = popplers.validation.StrField()
        staff_id = popplers.validation.IntField(nullable=True)
        customer_id = popplers.validation.IntField(nullable=True)
        roles = popplers.validation.ListField(popplers.validation.StrField())
        permissions = popplers.validation.ListField(popplers.validation.StrField())

    permissions = []
    response_schema = ResponseSchema

    async def get(self, request):
        me = {
            "id": self.account.id,
            "email": self.account.email,
            "staff_id": self.account.staff_id,
            "customer_id": self.account.customer_id,
            "roles": [role.name for role in self.account.roles],
            "permissions": sorted(self.account.permissions),
        }
        return self.respond(me)


class PasswordUpdateHandler(AuthedHandler):
    """Change your password. Needs the current one too, so a leaked token
    alone can't take over the account.
    """

    class BodySchema(popplers.validation.Schema):
        current_password = popplers.validation.StrField(min_length=1, strip=False)
        new_password = popplers.validation.StrField(min_length=12, max_length=200, strip=False)

    permissions = []
    body_schema = BodySchema

    async def put(self, request):
        data = await self.body()

        if not await check_password(self.db, self.account.email, data["current_password"]):
            raise popplers.ValidationError({"current_password": "Doesn't match your current password"})

        password_hash = await popplers.auth.hash_password(data["new_password"])
        await queries.set_password_hash(
            self.db,
            account_id=self.account.id,
            password_hash=password_hash,
        )
        return popplers.Response(status_code=204)


class TokenSchema(popplers.validation.Schema):
    """A token, never the token itself: that's only sent once, when it's
    created.
    """

    id = popplers.validation.IntField()
    name = popplers.validation.StrField()
    expires_at = popplers.validation.DateTimeField(nullable=True)
    last_used_at = popplers.validation.DateTimeField(nullable=True)
    created_at = popplers.validation.DateTimeField()


class BaseTokenHandler(AuthedHandler):
    """Shared by every token handler. Only ever the signed-in account's own
    tokens.
    """

    async def list_objects(self, request, params):
        """A page of your live tokens, for list params from a ListSchema."""
        return await queries.list_tokens(self.db, account_id=self.account.id, **params)

    async def get_object(self, request):
        """Your live token in the URL, or a 404. Someone else's is a 404 too."""
        token = await queries.get_token(
            self.db,
            account_id=self.account.id,
            token_id=request.path_params.id,
        )
        if not token:
            raise popplers.HTTPError(
                status_code=404,
                developer_message=f"No token with id {request.path_params.id}",
                user_message="We couldn't find that token.",
            )

        return token


class TokenListHandler(BaseTokenHandler):
    """Your live API tokens. Never the tokens themselves."""

    class QuerySchema(popplers.validation.ListSchema):
        sortable = ("created_at", "name", "last_used_at", "expires_at")
        default_sort = "-created_at"

    class ResponseSchema(popplers.validation.PageSchema):
        item_schema = TokenSchema

    permissions = []
    query_schema = QuerySchema
    response_schema = ResponseSchema

    async def get(self, request):
        params = self.query()
        page = await self.list_objects(request, params)
        return self.respond(page)


class TokenCreateHandler(BaseTokenHandler):
    """Create an API token. It's shown once, here; keep it somewhere safe."""

    class BodySchema(popplers.validation.Schema):
        name = popplers.validation.StrField(min_length=1, max_length=100)
        expires_in_days = popplers.validation.PositiveIntField(max=365, default=None)

    permissions = []
    body_schema = BodySchema
    response_schema = NewTokenSchema

    async def post(self, request):
        data = await self.body()

        expires_at = None
        if data["expires_in_days"]:
            expires_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=data["expires_in_days"])

        # Only the token's hash is stored.
        token = popplers.auth.new_token(prefix=TOKEN_PREFIX)
        created = await queries.create_token(
            self.db,
            account_id=self.account.id,
            name=data["name"],
            token_hash=popplers.auth.hash_token(token),
            expires_at=expires_at,
        )

        return self.respond({**created, "token": token}, status_code=201)


class TokenDeleteHandler(BaseTokenHandler):
    """Revoke one of your tokens. It stops working immediately."""

    permissions = []

    async def delete(self, request):
        token = await self.get_object(request)
        await queries.revoke_token(self.db, account_id=self.account.id, token_id=token.id)
        return popplers.Response(status_code=204)
