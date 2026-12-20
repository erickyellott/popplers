"""Argon2id passwords: the current first choice for storing passwords.

Layered on `popplers.auth`, with one dependency: argon2-cffi (the `argon2`
extra). Import it explicitly with `import popplers.argon2`. The functions
match `popplers.auth`'s scrypt ones, so switching is a change of module:

    stored = await popplers.argon2.hash_password(password)  # "$argon2id$v=19$m=65536,t=3,p=4$..."
    ok = await popplers.argon2.verify_password(password, stored)

Each module verifies the other's hashes, so an app can move from scrypt to
argon2id without resetting passwords: verify whatever is stored, and when
`needs_rehash` says so, hash the password again and store the new one.
"""

import asyncio

import argon2
import argon2.exceptions

from popplers import auth

# argon2-cffi's defaults, RFC 9106's low-memory profile: 64 MB, 3 passes, 4
# lanes. Stored with each hash, so they can change.
hasher = argon2.PasswordHasher()


async def hash_password(password):
    """Hash a password for storage, as "$argon2id$v=19$m=...,t=...,p=...$salt$hash".

    Runs in a thread: argon2id is deliberately slow, and would otherwise
    block every other request while it works.
    """
    return await asyncio.to_thread(hasher.hash, password)


# A hash of a random password with the default settings, for verify_password
# to check against when there's no real one.
DUMMY_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$"
    "pyjLZwySsZ+kmoqmKMZxdQ$qWYCd1DjQLrq+efd7Xa/yNkFM9g+q5Yg4hWT/w0C3Aw"
)


async def verify_password(password, stored):
    """Whether `password` matches a stored hash, argon2id or scrypt.

    With no stored hash (an unknown user, say), it still does the work
    against a dummy hash and returns False, so the time taken doesn't reveal
    whether the user exists. A scrypt hash is checked by `popplers.auth`.
    """
    if stored and not stored.startswith("$argon2"):
        return await auth.verify_password(password, stored)

    try:
        await asyncio.to_thread(hasher.verify, stored or DUMMY_HASH, password)
    except argon2.exceptions.VerificationError, argon2.exceptions.InvalidHashError:
        return False

    return bool(stored)


def needs_rehash(stored):
    """Whether a stored hash should be hashed again with today's settings.

    True for a scrypt hash, or an argon2id one with older settings than
    `hasher`'s. Check after a successful sign-in, while you have the password.

    Example:

        if await popplers.argon2.verify_password(password, row.password_hash):
            if popplers.argon2.needs_rehash(row.password_hash):
                new_hash = await popplers.argon2.hash_password(password)
                await queries.set_password_hash(db, account_id=row.id, password_hash=new_hash)
    """
    if not stored.startswith("$argon2"):
        return True

    return hasher.check_needs_rehash(stored)
