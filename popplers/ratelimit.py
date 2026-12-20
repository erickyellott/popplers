"""Rate limiting: slow down password guessing and other abuse.

    login_ip = Limiter(burst=50, refill_every=datetime.timedelta(minutes=1))

    async def post(self, request):
        ip = client_ip(request)
        await login_ip.check(ip)          # 429 if they're out of tries
        if not password_ok:
            await login_ip.hit(ip)        # count the failure
            raise HTTPError(401)

A limiter lets each key (an IP, an email) make `burst` attempts at once, then
one more every `refill_every`, forever. Someone who mistypes their password a
few times never notices; someone guessing gets `burst` tries, then one a
minute however fast they send.

How it works: GCRA, the generic cell rate algorithm, which behaves like a
leaky bucket but stores one number per key. Each key has a time, its
"theoretical arrival time": how far into the future it has spent its
allowance. Every attempt pushes that time `refill_every` later, and an
attempt that would push it more than `burst * refill_every` past now is
refused. Time passing is what frees room. A refused attempt changes nothing,
so a refusal costs one lookup and no write, and hammering doesn't extend a
lockout: the worst case for a real person is one try per `refill_every`.

Keys live in memory (MemoryStore), so they reset when the process restarts
and aren't shared between processes. That's right for an app that runs one
process; several processes need a shared store (Redis, say) with the same
one method, `attempt`.
"""

import datetime
import ipaddress
import math
import time

from popplers.errors import HTTPError


class MemoryStore:
    """Each key's time, in a dict, for one process.

    Expired keys are swept out now and then, and `max_keys` caps the dict so
    a flood of new keys (random IPs) can't grow it without bound: past the
    cap, the oldest keys are dropped, which only forgives them.
    """

    def __init__(self, max_keys=100_000, clock=time.monotonic):
        self.max_keys = max_keys
        self.clock = clock
        self.times = {}
        self.next_sweep = 0.0

    async def attempt(self, key, interval, tolerance, record):
        """The GCRA step, done without awaiting, so it's atomic under
        asyncio. Returns 0 if the attempt is allowed (and recorded, if
        `record`), or the seconds until it would be.
        """
        now = self.clock()
        new_time = max(self.times.get(key, now), now) + interval
        wait = new_time - now - tolerance
        if wait > 0:
            return wait
        if record:
            self.times.pop(key, None)  # re-insert, so the dict stays oldest-first
            self.times[key] = new_time
            self.prune(now)
        return 0.0

    async def reset(self, key):
        self.times.pop(key, None)

    def prune(self, now):
        if now >= self.next_sweep:
            self.times = {key: at for key, at in self.times.items() if at > now}
            self.next_sweep = now + 60
        while len(self.times) > self.max_keys:
            del self.times[next(iter(self.times))]


class Limiter:
    """`burst` attempts at once, then one per `refill_every`, per key.

    Use a key prefix per limiter if they share a store. Methods:

    - `check(key)`: raise a 429 if the key is out of attempts. Records
      nothing: call it before the expensive or risky work.
    - `hit(key)`: count an attempt, like a failed login.
    - `take(key)`: check and count in one step, for things where every
      attempt counts, like sending a reset email.
    - `reset(key)`: forget the key, like after a successful login.
    """

    def __init__(self, burst, refill_every, store=None, message="Too many attempts"):
        if isinstance(refill_every, datetime.timedelta):
            refill_every = refill_every.total_seconds()
        self.interval = float(refill_every)
        self.tolerance = self.interval * burst
        self.store = store or MemoryStore()
        self.message = message

    async def check(self, key):
        self.raise_if_waiting(await self.store.attempt(key, self.interval, self.tolerance, record=False))

    async def hit(self, key):
        # A hit past the limit (two requests raced past check) is dropped,
        # which is no worse than refusing it.
        await self.store.attempt(key, self.interval, self.tolerance, record=True)

    async def take(self, key):
        self.raise_if_waiting(await self.store.attempt(key, self.interval, self.tolerance, record=True))

    async def reset(self, key):
        await self.store.reset(key)

    def raise_if_waiting(self, wait):
        if wait <= 0:
            return
        seconds = math.ceil(wait)
        minutes = math.ceil(seconds / 60)
        raise HTTPError(
            status_code=429,
            developer_message=f"{self.message}; retry after {seconds} s",
            user_message=f"{self.message}. Try again in {minutes} minute{'' if minutes == 1 else 's'}.",
            error_code="RATE_LIMITED",
            headers={"retry-after": str(seconds)},
        )


PRIVATE_NETWORKS = [
    ipaddress.ip_network(network)
    for network in (
        "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
        "::1/128", "fc00::/7", "fe80::/10",
    )
]


def client_ip(request, trusted_proxies=PRIVATE_NETWORKS):
    """The address of whoever sent the request, through your proxies.

    Behind a proxy, the connection comes from the proxy, and the real
    address is in X-Forwarded-For, which each proxy appends to:
    "client, proxy1, proxy2". Anyone can send that header, so only the
    entries your own proxies added can be believed. Reading from the right,
    skip addresses in `trusted_proxies`; the first one that isn't is the
    client. If the connection itself isn't from a trusted proxy, the header
    is ignored entirely.

    The default trusts private networks, which fits an app whose proxies
    (Caddy, nginx, a load balancer) reach it over a private or Docker
    network, and whose public edge proxy replaces any X-Forwarded-For the
    client sent. Pass your own list otherwise.
    """
    peer = (request.client or ("",))[0]
    chain = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    chain.append(peer)

    def trusted(address):
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            return False
        return any(ip in network for network in trusted_proxies)

    if not trusted(peer):
        return peer
    for address in reversed(chain):
        if not trusted(address):
            return address
    return chain[0]
