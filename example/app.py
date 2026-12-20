"""Planet Express API, the popplers example app.

Run it, with Postgres running and example/schema.sql applied:

    cd example
    PYTHONPATH=.. uv run --with uvicorn --with "psycopg[binary,pool]" --with jinja2 \\
        uvicorn app:app --reload --reload-dir ..

DATABASE_URL defaults to postgresql://localhost/popplers.

Open http://localhost:8000/ in a browser to browse the API: every response
is a page there, with forms for each verb. It signs in with your browser's
email and password prompt.

Every endpoint except /livez, /readyz, /track, and /login needs a token or
a password. Most are staff-only. /me, /me/password, and /tokens work for any
account, and customers can list and view their own shipments. The seed data
has development accounts for staff (farnsworth, leela, hermes, fry @planetexpress.com) and
customers (lrrr@omicronpersei8.gov, mom@momcorp.com): each has the password
<name>-dev and the token pe_dev_<name>, where <name> is before the @.

Try it:

    set -x TOKEN pe_dev_leela
    curl localhost:8000/me -H "authorization: Bearer $TOKEN"
    curl localhost:8000/me -u leela@planetexpress.com:leela-dev
    curl localhost:8000/shipments -u lrrr@omicronpersei8.gov:lrrr-dev
    curl -X POST localhost:8000/login \\
        -H "content-type: application/json" \\
        -d '{"email": "leela@planetexpress.com", "password": "leela-dev"}'

    curl localhost:8000/livez
    curl localhost:8000/readyz
    curl "localhost:8000/shipments?status=lost&planet=earth&sort=customer_name"
    curl "localhost:8000/shipments?page=2&page_size=10"
    curl localhost:8000/shipments/1
    curl localhost:8000/track/<tracking uuid from a shipment>
    curl -X POST localhost:8000/shipments \\
        -H "content-type: application/json" \\
        -d '{"customer_id": 3, "destination_id": 6,
             "contents": "Flowers", "weight_kg": 1.5}'
    curl -X PUT localhost:8000/shipments/1 \\
        -H "content-type: application/json" \\
        -d '{"customer_id": 3, "destination_id": 6, "crew_id": null,
             "contents": "Flowers", "weight_kg": 2.5}'
    curl localhost:8000/shipments/1/history
    curl -X POST localhost:8000/shipments/1/history \\
        -H "content-type: application/json" \\
        -d '{"status": "lost", "note": "Eaten by Nibbler"}'
    curl -X DELETE localhost:8000/shipments/1
    curl localhost:8000/planets
    curl "localhost:8000/customers?planet=earth"
    curl "localhost:8000/staff?crew_eligible=true"
    curl localhost:8000/staff/2
    curl localhost:8000/crews
    curl localhost:8000/crews/main-crew
    curl -X PUT localhost:8000/crews/b-team \\
        -H "content-type: application/json" -d '{"member_ids": [4, 5, 3]}'
"""

import os

import popplers
import popplers.browsable
import popplers.pg

import auth
import shipping
import staff

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://localhost/popplers")


class PlanetExpressApp(popplers.rest.JSONApp):
    async def startup(self):
        self.db = popplers.pg.Database(url=DATABASE_URL)
        await self.db.open()

    async def shutdown(self):
        if self.db:
            await self.db.close()

    def handle_exception(self, request, exc):
        if error := popplers.pg.http_error(exc):
            return self.handle_error(request, error)

        return super().handle_exception(request, exc)

    async def after(self, request, response):
        # A browser gets an HTML page; everything else, the JSON.
        return popplers.browsable.render(
            app=self,
            request=request,
            response=response,
            title="Planet Express API",
        )


class LiveHandler(popplers.Handler):
    """Is the process up? Never checks the database: a database outage
    shouldn't make k8s restart every pod.
    """

    async def get(self, request):
        return popplers.Response("ok\n")


class ReadyHandler(popplers.rest.JSONHandler):
    """Can this pod take traffic? Reports each dependency, most important
    first. While any is down it's a 503, so k8s stops routing to the pod,
    without restarting it.
    """

    class ResponseSchema(popplers.validation.Schema):
        postgres = popplers.validation.ChoiceField(["ok", "unavailable"])

    response_schema = ResponseSchema

    async def get(self, request):
        checks = {
            "postgres": "ok" if await self.db.ping() else "unavailable",
        }
        ready = all(status == "ok" for status in checks.values())
        return self.respond(checks, status_code=200 if ready else 503)


class ErrorHandler(popplers.Handler):
    """Raises on purpose, to show what an unhandled exception looks like."""

    async def get(self, request):
        raise RuntimeError("Bender pawned the server for scrap")


routes = [
    ("/",                           "GET",    popplers.browsable.RootHandler),

    ("/livez",                      "GET",    LiveHandler),
    ("/readyz",                     "GET",    ReadyHandler),
    ("/error",                      "GET",    ErrorHandler),

    ("/shipments",                  "GET",    shipping.ShipmentListHandler),
    ("/shipments",                  "POST",   shipping.ShipmentCreateHandler),
    ("/shipments/:id(int)",         "GET",    shipping.ShipmentRetrieveHandler),
    ("/shipments/:id(int)",         "PUT",    shipping.ShipmentUpdateHandler),
    ("/shipments/:id(int)",         "DELETE", shipping.ShipmentDeleteHandler),

    ("/shipments/:id(int)/history", "GET",    shipping.ShipmentHistoryListHandler),
    ("/shipments/:id(int)/history", "POST",   shipping.ShipmentHistoryCreateHandler),
    ("/track/:tracking(uuid)",      "GET",    shipping.ShipmentTrackingHandler),

    ("/planets",                    "GET",    shipping.PlanetListHandler),
    ("/planets/:id(int)",           "GET",    shipping.PlanetRetrieveHandler),

    ("/customers",                  "GET",    shipping.CustomerListHandler),
    ("/customers/:id(int)",         "GET",    shipping.CustomerRetrieveHandler),

    ("/staff",                      "GET",    staff.StaffListHandler),
    ("/staff/:id(int)",             "GET",    staff.StaffRetrieveHandler),

    ("/crews",                      "GET",    staff.CrewListHandler),
    ("/crews/:slug(slug)",          "GET",    staff.CrewRetrieveHandler),
    ("/crews/:slug(slug)",          "PUT",    staff.CrewUpdateHandler),

    ("/login",                      "POST",   auth.LoginHandler),
    ("/me",                         "GET",    auth.MeRetrieveHandler),
    ("/me/password",                "PUT",    auth.PasswordUpdateHandler),
    ("/tokens",                     "GET",    auth.TokenListHandler),
    ("/tokens",                     "POST",   auth.TokenCreateHandler),
    ("/tokens/:id(int)",            "DELETE", auth.TokenDeleteHandler),
]

router = popplers.Router(routes=routes)

app = PlanetExpressApp(router=router, policy=auth.policy)
