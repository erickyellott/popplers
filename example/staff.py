"""Staff and the crews they fly on."""

import popplers

import auth
import queries


class StaffSchema(popplers.validation.Schema):
    """A staff member, with the crews they're on."""

    class CrewSchema(popplers.validation.Schema):
        id = popplers.validation.IntField()
        slug = popplers.validation.StrField()
        name = popplers.validation.StrField()

    id = popplers.validation.IntField()
    name = popplers.validation.StrField()
    title = popplers.validation.StrField()
    crew_eligible = popplers.validation.BoolField()
    crews = popplers.validation.ListField(CrewSchema())
    created_at = popplers.validation.DateTimeField()
    updated_at = popplers.validation.DateTimeField()


class BaseStaffHandler(auth.AuthedHandler):
    """Shared by every staff handler."""

    async def list_objects(self, request, params):
        """A page of staff, for list params from a ListSchema."""
        return await queries.list_staff(self.db, **params)

    async def get_object(self, request):
        """The staff member in the URL, or a 404."""
        staff_member = await queries.get_staff(self.db, request.path_params.id)
        if not staff_member:
            raise popplers.HTTPError(
                status_code=404,
                developer_message=f"No staff member with id {request.path_params.id}",
                user_message="We couldn't find that staff member.",
            )

        return staff_member

    async def add_related(self, staff):
        """Set each staff member's crews, for handlers that send staff.

        One query for the memberships and one for the crews, for all the
        staff together, not one per staff member.
        """
        staff_ids = list({staff_member.id for staff_member in staff})
        memberships = await queries.list_crew_members(self.db, staff_ids=staff_ids)

        crew_ids = list({membership.crew_id for membership in memberships})
        crews = {}
        for crew in await queries.list_crews(self.db, ids=crew_ids):
            crews[crew.id] = crew

        crews_by_staff = {staff_member.id: [] for staff_member in staff}
        for membership in memberships:
            crews_by_staff[membership.staff_id].append(crews[membership.crew_id])

        for staff_member in staff:
            staff_member["crews"] = sorted(crews_by_staff[staff_member.id], key=lambda crew: crew.name)


class StaffListHandler(BaseStaffHandler):
    """Everyone who works at Planet Express."""

    class QuerySchema(popplers.validation.ListSchema):
        sortable = ("name", "title")
        default_sort = "name"

        crew_eligible = popplers.validation.BoolField(default=None)

    class ResponseSchema(popplers.validation.PageSchema):
        item_schema = StaffSchema

    permissions = ["staff.read"]
    query_schema = QuerySchema
    response_schema = ResponseSchema

    async def get(self, request):
        params = self.query()
        page = await self.list_objects(request, params)
        await self.add_related(page["items"])
        return self.respond(page)


class StaffRetrieveHandler(BaseStaffHandler):
    """One staff member, with the crews they're on."""

    permissions = ["staff.read"]
    response_schema = StaffSchema

    async def get(self, request):
        staff_member = await self.get_object(request)
        await self.add_related([staff_member])
        return self.respond(staff_member)


class CrewSchema(popplers.validation.Schema):
    """A crew, with its members and how many shipments it has."""

    class MemberSchema(popplers.validation.Schema):
        id = popplers.validation.IntField()
        name = popplers.validation.StrField()

    id = popplers.validation.IntField()
    slug = popplers.validation.StrField()
    name = popplers.validation.StrField()
    members = popplers.validation.ListField(MemberSchema())
    shipment_count = popplers.validation.IntField()
    created_at = popplers.validation.DateTimeField()
    updated_at = popplers.validation.DateTimeField()


class BaseCrewHandler(auth.AuthedHandler):
    """Shared by every crew handler."""

    async def list_objects(self, request, params):
        """A page of crews, for list params from a ListSchema."""
        return await queries.list_crews(self.db, **params)

    async def get_object(self, request):
        """The crew in the URL, or a 404."""
        slug = request.path_params.slug
        crew = await queries.get_crew(self.db, slug=slug)
        if not crew:
            raise popplers.HTTPError(
                status_code=404,
                developer_message=f"No crew {slug!r}",
                user_message="We couldn't find that crew.",
            )

        return crew

    async def add_related(self, crews):
        """Set each crew's members and shipment count, for handlers that
        send crews.

        One query each for the memberships, the staff, and the counts, for
        all the crews together, not one per crew.
        """
        crew_ids = list({crew.id for crew in crews})
        memberships = await queries.list_crew_members(self.db, crew_ids=crew_ids)

        staff_ids = list({membership.staff_id for membership in memberships})
        staff = {}
        for staff_member in await queries.list_staff(self.db, ids=staff_ids):
            staff[staff_member.id] = staff_member

        counts = {}
        for row in await queries.count_shipments_by_crew(self.db, crew_ids):
            counts[row.crew_id] = row.count

        members_by_crew = {crew.id: [] for crew in crews}
        for membership in memberships:
            members_by_crew[membership.crew_id].append(staff[membership.staff_id])

        for crew in crews:
            crew["members"] = sorted(members_by_crew[crew.id], key=lambda staff_member: staff_member.name)
            crew["shipment_count"] = counts.get(crew.id, 0)


class CrewListHandler(BaseCrewHandler):
    """Every crew, with its members."""

    class QuerySchema(popplers.validation.ListSchema):
        sortable = ("name",)
        default_sort = "name"

    class ResponseSchema(popplers.validation.PageSchema):
        item_schema = CrewSchema

    permissions = ["crew.read"]
    query_schema = QuerySchema
    response_schema = ResponseSchema

    async def get(self, request):
        params = self.query()
        page = await self.list_objects(request, params)
        await self.add_related(page["items"])
        return self.respond(page)


class CrewRetrieveHandler(BaseCrewHandler):
    """One crew, with its members and how many shipments it has."""

    permissions = ["crew.read"]
    response_schema = CrewSchema

    async def get(self, request):
        crew = await self.get_object(request)
        await self.add_related([crew])
        return self.respond(crew)


class CrewUpdateHandler(BaseCrewHandler):
    """Set a crew's members: send the full list, and anyone not in it comes
    off the crew.

    The removals and additions run in one transaction, so a failure leaves
    the crew as it was, never half-changed. The crew is locked first, so
    two changes to the same crew run one after the other: the result is
    exactly the list the last one sent.
    """

    class BodySchema(popplers.validation.Schema):
        member_ids = popplers.validation.ListField(popplers.validation.PositiveIntField())

    permissions = ["crew.manage"]
    body_schema = BodySchema
    response_schema = CrewSchema

    async def put(self, request):
        crew = await self.get_object(request)
        data = await self.body()

        member_ids = list(dict.fromkeys(data["member_ids"]))  # drops repeats, keeps order
        staff = {}
        for staff_member in await queries.list_staff(self.db, ids=member_ids):
            staff[staff_member.id] = staff_member

        errors = {}
        for index, staff_id in enumerate(member_ids):
            if staff_id not in staff:
                errors[index] = f"No staff member with id {staff_id}"
            elif not staff[staff_id].crew_eligible:
                errors[index] = f"{staff[staff_id].name} can't be on a crew"

        if errors:
            # The same shape ListField gives its own item errors.
            item_errors = popplers.ValidationError(field_errors=errors)
            raise popplers.ValidationError({"member_ids": item_errors.as_dict()})

        wanted = set(member_ids)

        async with self.db.transaction() as tx:
            current = await queries.lock_crew_members(tx, crew.id)
            await queries.remove_crew_members(tx, crew_id=crew.id, staff_ids=current - wanted)
            await queries.add_crew_members(tx, crew_id=crew.id, staff_ids=wanted - current)

        crew = await queries.get_crew(self.db, crew_id=crew.id)
        await self.add_related([crew])
        return self.respond(crew)
