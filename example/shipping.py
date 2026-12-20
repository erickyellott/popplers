"""Shipments, tracking, and who and where they ship to: customers and
planets.
"""

import popplers

import auth
import queries


STATUSES = ("pending", "in_transit", "delivered", "lost")


class PlanetSchema(popplers.validation.Schema):
    id = popplers.validation.IntField()
    name = popplers.validation.StrField()
    sector = popplers.validation.StrField()
    created_at = popplers.validation.DateTimeField()
    updated_at = popplers.validation.DateTimeField()


class CustomerSchema(popplers.validation.Schema):
    id = popplers.validation.IntField()
    name = popplers.validation.StrField()
    planet_id = popplers.validation.IntField()
    planet_name = popplers.validation.StrField()
    created_at = popplers.validation.DateTimeField()
    updated_at = popplers.validation.DateTimeField()


class ShipmentSchema(popplers.validation.Schema):
    """A shipment, with its customer, destination, and crew. Its history
    has its own endpoint, /shipments/:id/history.
    """

    class CrewSchema(popplers.validation.Schema):
        id = popplers.validation.IntField()
        slug = popplers.validation.StrField()
        name = popplers.validation.StrField()

    id = popplers.validation.IntField()
    tracking = popplers.validation.UUIDField()
    contents = popplers.validation.StrField()
    weight_kg = popplers.validation.FloatField()
    status = popplers.validation.ChoiceField(STATUSES)
    customer_id = popplers.validation.IntField()
    customer = CustomerSchema()
    destination_id = popplers.validation.IntField()
    destination = PlanetSchema()
    crew_id = popplers.validation.IntField(nullable=True)
    crew = CrewSchema(nullable=True)
    created_at = popplers.validation.DateTimeField()
    updated_at = popplers.validation.DateTimeField()


class ShipmentHistorySchema(popplers.validation.Schema):
    """One entry in a shipment's history: a status, and when."""

    status = popplers.validation.ChoiceField(STATUSES)
    note = popplers.validation.StrField(nullable=True)
    created_at = popplers.validation.DateTimeField()


class BaseShipmentHandler(auth.AuthedHandler):
    """Shared by every signed-in shipment handler. Staff see every shipment;
    a customer only their own.
    """

    async def list_objects(self, request, params):
        """A page of shipments, for list params from a ListSchema. For a
        customer, only their own, whatever customer_id the client sent.
        """
        if customer_id := self.customer_scope():
            params["customer_id"] = customer_id

        return await queries.list_shipments(self.db, **params)

    async def get_object(self, request):
        """The shipment in the URL, or a 404. A customer only finds their
        own; anyone else's is a 404 too, so its existence isn't revealed.
        """
        shipment = await queries.get_shipment(
            self.db,
            shipment_id=request.path_params.id,
            customer_id=self.customer_scope(),
        )
        if not shipment:
            raise popplers.HTTPError(
                status_code=404,
                developer_message=f"No shipment with id {request.path_params.id}",
                user_message="We couldn't find that shipment.",
            )

        return shipment

    async def add_related(self, shipments):
        """Set each shipment's customer, destination, and crew, for handlers
        that send shipments.

        One query per relation for all the shipments together, not one per
        shipment: a page of 100 is 3 more queries, not 300.
        """
        customer_ids = list({shipment.customer_id for shipment in shipments})
        customers = {}
        for customer in await queries.list_customers(self.db, ids=customer_ids):
            customers[customer.id] = customer

        planet_ids = list({shipment.destination_id for shipment in shipments})
        planets = {}
        for planet in await queries.list_planets(self.db, ids=planet_ids):
            planets[planet.id] = planet

        crew_ids = list({shipment.crew_id for shipment in shipments if shipment.crew_id})
        crews = {}
        for crew in await queries.list_crews(self.db, ids=crew_ids):
            crews[crew.id] = crew

        for shipment in shipments:
            shipment["customer"] = customers[shipment.customer_id]
            shipment["destination"] = planets[shipment.destination_id]
            shipment["crew"] = crews.get(shipment.crew_id)


class ShipmentListHandler(BaseShipmentHandler):
    """A page of shipments."""

    class QuerySchema(popplers.validation.ListSchema):
        sortable = (
            "created_at", "updated_at", "weight_kg", "status",
            "customer_name", "destination_name",
        )
        default_sort = "-created_at"

        # default=None, so every filter is always present: None turns it off.
        q = popplers.validation.StrField(default=None)
        status = popplers.validation.ListField(
            popplers.validation.ChoiceField(STATUSES),
            default=None,
        )
        max_weight = popplers.validation.FloatField(min=0, default=None)
        planet = popplers.validation.StrField(default=None)
        crew_id = popplers.validation.PositiveIntField(default=None)
        customer_id = popplers.validation.PositiveIntField(default=None)

    class ResponseSchema(popplers.validation.PageSchema):
        item_schema = ShipmentSchema

    permissions = ["shipment.read"]
    query_schema = QuerySchema
    response_schema = ResponseSchema

    async def get(self, request):
        params = self.query()
        page = await self.list_objects(request, params)
        await self.add_related(page["items"])
        return self.respond(page)


class ShipmentCreateHandler(BaseShipmentHandler):
    """Create a shipment, with its first event. Staff only."""

    class BodySchema(popplers.validation.Schema):
        customer_id = popplers.validation.PositiveIntField()
        destination_id = popplers.validation.PositiveIntField()
        crew_id = popplers.validation.PositiveIntField(default=None)
        contents = popplers.validation.StrField(min_length=1, max_length=500)
        weight_kg = popplers.validation.FloatField(min=0)

    permissions = ["shipment.create"]
    body_schema = BodySchema
    response_schema = ShipmentSchema

    async def post(self, request):
        data = await self.body()

        shipment_id = await queries.create_shipment(self.db, data)
        shipment = await queries.get_shipment(self.db, shipment_id)
        await self.add_related([shipment])
        return self.respond(
            shipment,
            status_code=201,
            headers={"location": f"/shipments/{shipment_id}"},
        )


class ShipmentRetrieveHandler(BaseShipmentHandler):
    """One shipment. Its history is at /shipments/:id/history."""

    permissions = ["shipment.read"]
    response_schema = ShipmentSchema

    async def get(self, request):
        shipment = await self.get_object(request)
        await self.add_related([shipment])
        return self.respond(shipment)


class ShipmentUpdateHandler(BaseShipmentHandler):
    """Replace a shipment's writable fields: send all of them. Its status
    changes by adding to its history instead, at
    /shipments/:id/history.
    """

    class BodySchema(popplers.validation.Schema):
        customer_id = popplers.validation.PositiveIntField()
        destination_id = popplers.validation.PositiveIntField()
        # Required, but may be null: send null to take it off a crew.
        crew_id = popplers.validation.PositiveIntField(nullable=True)
        contents = popplers.validation.StrField(min_length=1, max_length=500)
        weight_kg = popplers.validation.FloatField(min=0)

    permissions = ["shipment.update"]
    body_schema = BodySchema
    response_schema = ShipmentSchema

    async def put(self, request):
        shipment = await self.get_object(request)
        data = await self.body()

        await queries.update_shipment(self.db, shipment_id=shipment.id, data=data)
        shipment = await queries.get_shipment(self.db, shipment.id)
        await self.add_related([shipment])
        return self.respond(shipment)


class ShipmentDeleteHandler(BaseShipmentHandler):
    """Delete a shipment and its history."""

    permissions = ["shipment.delete"]

    async def delete(self, request):
        shipment = await self.get_object(request)
        await queries.delete_shipment(self.db, shipment.id)
        return popplers.Response(status_code=204)


class ShipmentHistoryListHandler(BaseShipmentHandler):
    """A shipment's history, oldest first."""

    class ResponseSchema(popplers.validation.Schema):
        items = popplers.validation.ListField(ShipmentHistorySchema())

    permissions = ["shipment.read"]
    response_schema = ResponseSchema

    async def get(self, request):
        shipment = await self.get_object(request)
        history = await queries.list_shipment_history(self.db, shipment.id)
        return self.respond({"items": history})


class ShipmentHistoryCreateHandler(BaseShipmentHandler):
    """Add an entry to a shipment's history, which sets its status.
    The only way a shipment's status changes.
    """

    class BodySchema(popplers.validation.Schema):
        status = popplers.validation.ChoiceField(STATUSES)
        note = popplers.validation.StrField(max_length=500, default=None)

    permissions = ["shipment.update"]
    body_schema = BodySchema
    response_schema = ShipmentHistorySchema

    async def post(self, request):
        shipment = await self.get_object(request)
        data = await self.body()

        entry = await queries.add_shipment_history(
            self.db,
            shipment_id=shipment.id,
            status=data["status"],
            note=data["note"],
        )
        return self.respond(entry, status_code=201)


class ShipmentTrackingHandler(popplers.rest.JSONHandler):
    """Track a shipment by its tracking number. Public, so it's not a
    BaseShipmentHandler, which needs a signed-in account.
    """

    class ResponseSchema(popplers.validation.Schema):
        """What anyone with a tracking number sees: where it's going and how
        it's doing, but not who sent it or who's flying it.
        """

        tracking = popplers.validation.UUIDField()
        status = popplers.validation.ChoiceField(STATUSES)
        destination = PlanetSchema()
        history = popplers.validation.ListField(ShipmentHistorySchema())
        created_at = popplers.validation.DateTimeField()
        updated_at = popplers.validation.DateTimeField()

    response_schema = ResponseSchema

    async def get(self, request):
        tracking = request.path_params.tracking
        shipment = await queries.get_shipment(self.db, tracking=tracking)
        if not shipment:
            raise popplers.HTTPError(
                status_code=404,
                developer_message=f"No shipment with tracking number {tracking}",
                user_message="We couldn't find a shipment with that tracking number.",
            )

        planets = await queries.list_planets(self.db, ids=[shipment.destination_id])
        history = await queries.list_shipment_history(self.db, shipment.id)
        return self.respond({**shipment, "destination": planets[0], "history": history})


class BasePlanetHandler(auth.AuthedHandler):
    """Shared by every planet handler."""

    async def list_objects(self, request, params):
        """A page of planets, for list params from a ListSchema."""
        return await queries.list_planets(self.db, **params)

    async def get_object(self, request):
        """The planet in the URL, or a 404."""
        planet = await queries.get_planet(self.db, request.path_params.id)
        if not planet:
            raise popplers.HTTPError(
                status_code=404,
                developer_message=f"No planet with id {request.path_params.id}",
                user_message="We couldn't find that planet.",
            )

        return planet


class PlanetListHandler(BasePlanetHandler):
    """Every planet Planet Express delivers to."""

    class QuerySchema(popplers.validation.ListSchema):
        sortable = ("name", "sector")
        default_sort = "name"

    class ResponseSchema(popplers.validation.PageSchema):
        item_schema = PlanetSchema

    permissions = ["planet.read"]
    query_schema = QuerySchema
    response_schema = ResponseSchema

    async def get(self, request):
        params = self.query()
        page = await self.list_objects(request, params)
        return self.respond(page)


class PlanetRetrieveHandler(BasePlanetHandler):
    """One planet."""

    permissions = ["planet.read"]
    response_schema = PlanetSchema

    async def get(self, request):
        planet = await self.get_object(request)
        return self.respond(planet)


class BaseCustomerHandler(auth.AuthedHandler):
    """Shared by every customer handler."""

    async def list_objects(self, request, params):
        """A page of customers, for list params from a ListSchema."""
        return await queries.list_customers(self.db, **params)

    async def get_object(self, request):
        """The customer in the URL, or a 404."""
        customer = await queries.get_customer(self.db, request.path_params.id)
        if not customer:
            raise popplers.HTTPError(
                status_code=404,
                developer_message=f"No customer with id {request.path_params.id}",
                user_message="We couldn't find that customer.",
            )

        return customer


class CustomerListHandler(BaseCustomerHandler):
    """Every customer, with their home planet."""

    class QuerySchema(popplers.validation.ListSchema):
        sortable = ("name", "planet_name")
        default_sort = "name"

        planet = popplers.validation.StrField(default=None)

    class ResponseSchema(popplers.validation.PageSchema):
        item_schema = CustomerSchema

    permissions = ["customer.read"]
    query_schema = QuerySchema
    response_schema = ResponseSchema

    async def get(self, request):
        params = self.query()
        page = await self.list_objects(request, params)
        return self.respond(page)


class CustomerRetrieveHandler(BaseCustomerHandler):
    """One customer, with their home planet."""

    permissions = ["customer.read"]
    response_schema = CustomerSchema

    async def get(self, request):
        customer = await self.get_object(request)
        return self.respond(customer)
