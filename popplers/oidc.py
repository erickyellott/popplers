"""Signing in with an identity provider: OpenID Connect, for a browser.

The app is the relying party. It sends the browser to the provider (Google,
Apple, Microsoft, ...), the provider sends it back with a code, and the app
trades the code for an ID token saying who the person is. One dependency,
httpx2 (the `oidc` extra); import it explicitly with `import popplers.oidc`.

    google = popplers.oidc.Provider(
        issuer="https://accounts.google.com",
        client_id=..., client_secret=..., redirect_uri=...,
    )
    url, pending = await google.start()           # redirect to url; keep pending
    identity = await google.finish(query, pending)  # who they are, or a 401

Popplers stores nothing: `pending` goes back to the app, which keeps it (a
short-lived cookie, usually) until the callback.
"""

import base64
import dataclasses
import hashlib
import json
import secrets
import time
import urllib.parse

import httpx2

from popplers.errors import HTTPError

DEFAULT_SCOPES = ("openid", "email", "profile")
TIMEOUT = 10  # seconds, for each request to the provider
LEEWAY = 60  # seconds of clock difference allowed when checking expiry
USER_MESSAGE = "Sign-in didn't work. Please try again."


@dataclasses.dataclass(frozen=True)
class Identity:
    """Who the provider says signed in."""

    subject: str  # the provider's id for them; never changes, unlike email
    email: str | None
    email_verified: bool
    name: str | None
    claims: dict  # everything in the ID token


def failed(why, debug=""):
    """The one error every failed sign-in gets: a 401, saying why only to
    the developer, so a probe learns nothing about which check failed.
    `debug` holds the provider's own response, which stays internal.
    """
    return HTTPError(
        status_code=401,
        developer_message=f"Sign-in failed: {why}",
        user_message=USER_MESSAGE,
        debug_message=debug or "",
    )


class Provider:
    """One identity provider, for one app (one client id)."""

    def __init__(self, *, issuer, client_id, client_secret, redirect_uri, scopes=DEFAULT_SCOPES):
        self.issuer = issuer
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.scopes = tuple(scopes)
        # The provider's own description of itself, from discover().
        self.configuration = None

    async def discover(self):
        """Read the provider's endpoints from its discovery document.

        Every OpenID Connect provider publishes one at a fixed path under its
        issuer, so an app configures only the issuer and never hardcodes
        endpoint URLs. Fetched once, then kept. Call it from `startup` to fail
        at boot on a wrong issuer instead of at someone's first sign-in.
        """
        if self.configuration is None:
            url = self.issuer.rstrip("/") + "/.well-known/openid-configuration"
            async with httpx2.AsyncClient(timeout=TIMEOUT) as client:
                response = await client.get(url)
                response.raise_for_status()
                configuration = response.json()

            # The document must name the issuer we asked for; a mismatch means
            # we're talking to the wrong server (OIDC Discovery 4.3).
            if configuration.get("issuer") != self.issuer:
                raise ValueError(
                    f"{url} says its issuer is {configuration.get('issuer')!r}, not {self.issuer!r}"
                )
            self.configuration = configuration

        return self.configuration

    async def start(self, **params):
        """Begin a sign-in: the URL to send the browser to, and `pending`.

        `pending` holds what the callback must see again, as one opaque
        string for the app to keep until then. Extra `params` go on the URL
        as-is, for provider options like prompt="select_account" or
        login_hint="leela@planetexpress.com".
        """
        configuration = await self.discover()

        # state: a random value the callback must bring back. It ties the
        # callback to this browser, so nobody can complete a sign-in they
        # started elsewhere (login CSRF).
        state = secrets.token_urlsafe(32)
        # nonce: goes into the ID token, tying the token to this attempt so
        # an old token can't be replayed.
        nonce = secrets.token_urlsafe(32)
        # PKCE (RFC 7636): keep a random verifier, send only its hash. The
        # code is useless without the verifier, so an intercepted code (from
        # a log, a referrer, a browser extension) can't be redeemed.
        verifier = secrets.token_urlsafe(64)

        query = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
            **params,
        }
        url = configuration["authorization_endpoint"] + "?" + urllib.parse.urlencode(query)
        pending = encode_pending({"state": state, "nonce": nonce, "verifier": verifier})
        return url, pending

    async def finish(self, query, pending):
        """Complete a sign-in from the callback: its query and `start`'s pending.

        Returns an Identity, or raises a 401 for anything off: no pending (it
        expired), the user said no, a state that doesn't match, a code the
        provider won't take, or an ID token that isn't for this app and
        this attempt.
        """
        values = decode_pending(pending)
        if values is None:
            raise failed("no pending sign-in (expired, or never started)")
        if error := query.get("error"):
            raise failed(f"the provider returned {error}", debug=query.get("error_description"))
        # Constant time, so the comparison doesn't leak how much matched.
        if not secrets.compare_digest(query.get("state") or "", values["state"]):
            raise failed("state doesn't match")
        code = query.get("code")
        if not code:
            raise failed("no code")

        tokens = await self.redeem(code, values["verifier"])
        claims = self.check_id_token(tokens.get("id_token"), values["nonce"])
        return Identity(
            subject=claims["sub"],
            email=claims.get("email"),
            email_verified=claims.get("email_verified") in (True, "true"),
            name=claims.get("name"),
            claims=claims,
        )

    async def redeem(self, code, verifier):
        """Trade the code (plus the PKCE verifier and our secret) for tokens,
        at the provider's token endpoint.
        """
        configuration = await self.discover()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": verifier,
        }
        # How the client proves who it is: HTTP Basic is the default every
        # provider must take (RFC 6749 2.3.1, with each part form-encoded);
        # some only take the id and secret in the form body.
        methods = configuration.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])
        headers = {"accept": "application/json"}
        if "client_secret_basic" in methods:
            pair = f"{urllib.parse.quote(self.client_id, safe='')}:{urllib.parse.quote(self.client_secret, safe='')}"
            headers["authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            form |= {"client_id": self.client_id, "client_secret": self.client_secret}

        try:
            async with httpx2.AsyncClient(timeout=TIMEOUT) as client:
                response = await client.post(configuration["token_endpoint"], data=form, headers=headers)
        except httpx2.HTTPError as exc:
            raise HTTPError(
                status_code=502,
                developer_message="Couldn't reach the provider's token endpoint",
                user_message="Couldn't reach the sign-in provider. Please try again.",
                debug_message=repr(exc),
            ) from exc
        if response.status_code != 200:
            raise failed(f"the token endpoint refused the code ({response.status_code})", debug=response.text[:500])
        return response.json()

    def check_id_token(self, id_token, nonce):
        """The ID token's claims, once they're shown to be for this app and
        this attempt.

        The signature isn't checked: the token came straight from the token
        endpoint over TLS, in our own request, which OpenID Connect Core
        3.1.3.7 accepts in its place. A token arriving any other way would
        need its signature checked.
        """
        claims = decode_jwt_claims(id_token)
        if claims is None:
            raise failed("no ID token, or not a JWT")
        if claims.get("iss") != self.issuer:
            raise failed(f"issuer is {claims.get('iss')!r}")
        audience = claims.get("aud")
        audiences = audience if isinstance(audience, list) else [audience]
        if self.client_id not in audiences:
            raise failed("the ID token isn't for this client")
        # With several audiences, the authorized party must be us.
        if len(audiences) > 1 and claims.get("azp") != self.client_id:
            raise failed("the ID token was issued to another party")
        if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < time.time() - LEEWAY:
            raise failed("the ID token has expired")
        if not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise failed("nonce doesn't match")
        if not claims.get("sub"):
            raise failed("no subject")
        return claims


def pkce_challenge(verifier):
    """The S256 code challenge for a PKCE verifier: base64url(SHA-256), unpadded."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def encode_pending(values):
    """Pack the values the callback needs into one cookie-safe string."""
    raw = json.dumps(values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_jwt_claims(token):
    """A JWT's middle part, its claims, as a dict; None if it isn't a JWT."""
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3:
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError:
        return None
    return claims if isinstance(claims, dict) else None


def decode_pending(pending):
    """Unpack `encode_pending`'s string; None if it's missing or malformed."""
    if not pending:
        return None
    try:
        raw = base64.urlsafe_b64decode(pending + "=" * (-len(pending) % 4))
        values = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(values, dict) or not {"state", "nonce", "verifier"} <= values.keys():
        return None
    return values
