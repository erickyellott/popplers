-- Planet Express example: tables and seed data.
-- Apply it once to an empty database:
--
--     psql -h localhost -d popplers -f example/schema.sql
--
-- Stands in until migrations exist (SPEC.md section 10).

CREATE TABLE planet (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name    text NOT NULL UNIQUE,
    sector  text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Someone who can log in: a staff member or a customer, each pointing here.
-- Knows nothing about the business, just how to sign in and what the login
-- may do.
CREATE TABLE account (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- Signs in with this. Stored lowercased, and looked up lowercased.
    email          text NOT NULL UNIQUE,
    password_hash  text,
    -- Role names from the app's auth policy: owner, staff, crew_manager,
    -- customer. Checked in the app, which knows the roles, not here.
    roles          text[] NOT NULL DEFAULT '{}',
    -- A disabled account can't sign in, by password or token.
    is_active      boolean NOT NULL DEFAULT true,
    last_login_at  timestamptz,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- One person, with at most one account. Most customers don't have one.
CREATE TABLE customer (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL UNIQUE,
    planet_id   bigint NOT NULL REFERENCES planet (id),
    account_id  bigint UNIQUE REFERENCES account (id),
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX customer_planet_id ON customer (planet_id);

CREATE TABLE staff (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name           text NOT NULL,
    title          text NOT NULL,
    crew_eligible  boolean NOT NULL DEFAULT false,
    account_id     bigint UNIQUE REFERENCES account (id),
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE crew (
    id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name  text NOT NULL UNIQUE,
    -- For URLs, from the name: "Main crew" is main-crew. Postgres keeps it
    -- in step with the name, so renaming a crew changes its URL.
    slug  text NOT NULL UNIQUE GENERATED ALWAYS AS (
        trim(both '-' from regexp_replace(lower(name), '[^a-z0-9]+', '-', 'g'))
    ) STORED,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- Who's on which crew. Only crew-eligible staff should be; the app checks.
CREATE TABLE crew_member (
    crew_id   bigint NOT NULL REFERENCES crew (id) ON DELETE CASCADE,
    staff_id  bigint NOT NULL REFERENCES staff (id),
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (crew_id, staff_id)
);

-- The primary key covers lookups by crew; this covers lookups by staff.
CREATE INDEX crew_member_staff_id ON crew_member (staff_id);

CREATE TABLE shipment (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tracking        uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    customer_id     bigint NOT NULL REFERENCES customer (id),
    destination_id  bigint NOT NULL REFERENCES planet (id),
    crew_id         bigint REFERENCES crew (id),
    contents        text NOT NULL,
    weight_kg       double precision NOT NULL CHECK (weight_kg >= 0),
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'in_transit', 'delivered', 'lost')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- Newest first is the usual listing order; id breaks ties.
CREATE INDEX shipment_created_at_id ON shipment (created_at DESC, id DESC);
CREATE INDEX shipment_customer_id ON shipment (customer_id);
CREATE INDEX shipment_destination_id ON shipment (destination_id);
CREATE INDEX shipment_crew_id ON shipment (crew_id);

-- API tokens. Only the SHA-256 hash is stored, never the token itself.
CREATE TABLE api_token (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id    bigint NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    name          text NOT NULL,
    token_hash    text NOT NULL UNIQUE,
    expires_at    timestamptz,
    revoked_at    timestamptz,
    last_used_at  timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX api_token_account_id ON api_token (account_id);

-- A shipment's history: one row per status change.
CREATE TABLE shipment_history (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    shipment_id  bigint NOT NULL REFERENCES shipment (id) ON DELETE CASCADE,
    status       text NOT NULL
                 CHECK (status IN ('pending', 'in_transit', 'delivered', 'lost')),
    note         text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX shipment_history_shipment_id ON shipment_history (shipment_id, created_at);

-- Every table has created_at and updated_at. Keep updated_at current on every
-- UPDATE, so no query has to remember to.
CREATE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER planet_set_updated_at
    BEFORE UPDATE ON planet
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER account_set_updated_at
    BEFORE UPDATE ON account
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER customer_set_updated_at
    BEFORE UPDATE ON customer
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER staff_set_updated_at
    BEFORE UPDATE ON staff
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER crew_set_updated_at
    BEFORE UPDATE ON crew
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER crew_member_set_updated_at
    BEFORE UPDATE ON crew_member
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER shipment_set_updated_at
    BEFORE UPDATE ON shipment
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER api_token_set_updated_at
    BEFORE UPDATE ON api_token
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();

CREATE TRIGGER shipment_history_set_updated_at
    BEFORE UPDATE ON shipment_history
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- Seed data. A fixed seed makes the generated rows the same on every run.
SELECT setseed(0.3000);

INSERT INTO planet (name, sector) VALUES
    ('Earth', 'Sol'),
    ('Moon', 'Sol'),
    ('Mars', 'Sol'),
    ('Neptune', 'Sol'),
    ('Omicron Persei 8', 'Omicron Persei'),
    ('Nimbus', 'Neutral Zone'),
    ('Wormulon', 'Slurm Nebula'),
    ('Eternium', 'Galactic Center'),
    ('Decapod 10', 'Decapod'),
    ('Chapek 9', 'Robot Sector'),
    ('Vergon 6', 'Vergon'),
    ('Amphibios 9', 'Amphibios');

INSERT INTO customer (name, planet_id)
SELECT v.name, p.id
FROM (VALUES
    ('Lrrr', 'Omicron Persei 8'),
    ('Mom', 'Earth'),
    ('Kif Kroker', 'Nimbus'),
    ('Zapp Brannigan', 'Nimbus'),
    ('Nibbler', 'Eternium'),
    ('Hypnotoad', 'Earth'),
    ('Elzar', 'Neptune'),
    ('Robot Devil', 'Earth'),
    ('Calculon', 'Earth'),
    ('Morbo', 'Earth'),
    ('Slurms MacKenzie', 'Wormulon'),
    ('Hattie McDoogal', 'Earth'),
    ('Don Bot', 'Earth'),
    ('Sal', 'Moon'),
    ('URL', 'Earth'),
    ('Mayor Poopenmeyer', 'Earth'),
    ('Linda van Schoonhoven', 'Earth'),
    ('Clamps', 'Earth'),
    ('Cubert Farnsworth', 'Earth'),
    ('Leo Wong', 'Mars'),
    ('LaBarbara Conrad', 'Earth'),
    ('Dwight Conrad', 'Earth')
) AS v (name, planet)
JOIN planet p ON p.name = v.planet;

INSERT INTO staff (name, title, crew_eligible) VALUES
    ('Turanga Leela', 'Captain', true),
    ('Philip J. Fry', 'Delivery boy', true),
    ('Bender Bending Rodríguez', 'Assistant manager of sinister operations', true),
    ('Amy Wong', 'Intern', true),
    ('John A. Zoidberg', 'Staff doctor', true),
    ('Hermes Conrad', 'Bureaucrat', false),
    ('Hubert J. Farnsworth', 'Owner', false),
    ('Scruffy', 'Janitor', false);

-- Development accounts, for four staff members and two customers. The
-- passwords are the name before the @ plus "-dev" (leela-dev, lrrr-dev), and
-- the tokens "pe_dev_" plus that name (pe_dev_leela, pe_dev_lrrr). Hashed
-- with popplers.auth; never seed real credentials this way.
INSERT INTO account (email, password_hash, roles) VALUES
    ('farnsworth@planetexpress.com', 'scrypt$16384$8$1$9dfa9bf8edf0f1e6348c1b1d77367d7a$3d07b7ff3047102067e982593690e6f692fc1e34813cd151bca9999d0f7ef1ea04a9a969ad0e5b13a20d27732ad61245a5c82219c068c02b626a940f699c86b9', '{owner}'),
    ('leela@planetexpress.com', 'scrypt$16384$8$1$9d8bb170bc9b9ef9a98195575448b9d1$d524340c208f52460c31e5e25d643d07ccc55647d382b3d9e52b686f305b818e346c3377355c29db0ad671e6fdf814682d2ef5fe81ca487270dd6d9640d305c6', '{staff,crew_manager}'),
    ('hermes@planetexpress.com', 'scrypt$16384$8$1$46bd9b17742a165f80db0c8647cdc40d$2d5e76aa9114178ec4d5b7ca4f1678fc79af57efd9463624e469bac42427d020149d03c06de118eb1e9953e58b3522be8670192bf43cae8018b0ab4c26c3b0f8', '{staff,crew_manager}'),
    ('fry@planetexpress.com', 'scrypt$16384$8$1$9b7c4c0bf9c9ce4ae900936fbb3e7adb$adc306fdee80fe773e4b124d7cc073b29ad1acef5a8365642b9c5d2730817498d4a90f289dd0928f9e0d373154273e1ac6f508f5542b3026404def4ea0277f3f', '{staff}'),
    ('lrrr@omicronpersei8.gov', 'scrypt$16384$8$1$3506e43c7b903813d743534e7debe744$986cff2374a9fe75295d9769cfb7048fd48a58d61192699c0750a7c9ecd2c72df5a34f08116a6f0d0e6125133824ac249f92bc2866d343b5677178d44c301002', '{customer}'),
    ('mom@momcorp.com', 'scrypt$16384$8$1$4ce4bc17781fe268b80bd01c565bdd0c$ef0dc655f9c4f17012dfc866a1782c22ed0a9c74edeb61d8e7a37c0a75c1705997afc7afd4bfa01cd1457dce3e2990beed37c741329afb6565d4b1722b0678da', '{customer}');

UPDATE staff SET account_id = account.id
FROM (VALUES
    ('farnsworth@planetexpress.com', 'Hubert J. Farnsworth'),
    ('leela@planetexpress.com', 'Turanga Leela'),
    ('hermes@planetexpress.com', 'Hermes Conrad'),
    ('fry@planetexpress.com', 'Philip J. Fry')
) AS v (email, staff)
JOIN account ON account.email = v.email
WHERE staff.name = v.staff;

UPDATE customer SET account_id = account.id
FROM (VALUES
    ('lrrr@omicronpersei8.gov', 'Lrrr'),
    ('mom@momcorp.com', 'Mom')
) AS v (email, customer)
JOIN account ON account.email = v.email
WHERE customer.name = v.customer;

INSERT INTO api_token (account_id, name, token_hash)
SELECT id, 'Development', encode(sha256(convert_to('pe_dev_' || split_part(email, '@', 1), 'UTF8')), 'hex')
FROM account;

INSERT INTO crew (name) VALUES ('Main crew'), ('B-team');

INSERT INTO crew_member (crew_id, staff_id)
SELECT c.id, s.id
FROM (VALUES
    ('Main crew', 'Turanga Leela'),
    ('Main crew', 'Philip J. Fry'),
    ('Main crew', 'Bender Bending Rodríguez'),
    ('B-team', 'Amy Wong'),
    ('B-team', 'John A. Zoidberg')
) AS v (crew, staff)
JOIN crew c ON c.name = v.crew
JOIN staff s ON s.name = v.staff;

-- 20 hand-written shipments, spread over the last year.
INSERT INTO shipment (customer_id, destination_id, crew_id, contents, weight_kg, status, created_at, updated_at)
SELECT c.id, p.id, cr.id, v.contents, v.weight_kg, v.status, v.created,
       least(v.created + random() * interval '10 days', now())
FROM (
    SELECT *, now() - random() * interval '365 days' AS created
    FROM (VALUES
        ('Lrrr', 'Omicron Persei 8', 'Main crew', 'Single Female Lawyer DVDs', 12.5, 'delivered'),
        ('Mom', 'Earth', 'Main crew', 'Hostile takeover paperwork', 3.0, 'in_transit'),
        ('Kif Kroker', 'Nimbus', 'Main crew', 'Ointment', 0.4, 'delivered'),
        ('Nibbler', 'Eternium', 'Main crew', 'Dark matter, one ton', 1000.0, 'lost'),
        ('Zapp Brannigan', 'Nimbus', NULL, 'Velour bathrobe', 2.2, 'pending'),
        ('Hypnotoad', 'Earth', 'B-team', 'Nothing. All glory to the Hypnotoad.', 0.0, 'delivered'),
        ('Elzar', 'Neptune', 'Main crew', 'Spice weasel, gallon', 4.0, 'in_transit'),
        ('Robot Devil', 'Earth', NULL, 'Fiddle, solid gold', 8.0, 'pending'),
        ('Calculon', 'Earth', 'B-team', 'Script for All My Circuits', 0.3, 'delivered'),
        ('Morbo', 'Earth', 'Main crew', 'Teleprompter', 15.0, 'in_transit'),
        ('Slurms MacKenzie', 'Wormulon', 'Main crew', 'Slurm, 500 cans', 250.0, 'lost'),
        ('Hattie McDoogal', 'Earth', NULL, 'Cat food, assorted', 6.5, 'pending'),
        ('Don Bot', 'Earth', 'B-team', 'Unmarked package', 9.9, 'in_transit'),
        ('Sal', 'Moon', 'Main crew', 'Whalers on the Moon merchandise', 20.0, 'delivered'),
        ('URL', 'Earth', NULL, 'Donuts, one dozen', 1.2, 'pending'),
        ('Mayor Poopenmeyer', 'Earth', 'B-team', 'Ceremonial key to the city', 0.8, 'delivered'),
        ('Lrrr', 'Omicron Persei 8', NULL, 'Ndnd''s anniversary gift', 40.0, 'pending'),
        ('Linda van Schoonhoven', 'Earth', 'B-team', 'Hair product', 0.6, 'in_transit'),
        ('Clamps', 'Earth', 'Main crew', 'Clamp polish', 0.2, 'lost'),
        ('Cubert Farnsworth', 'Earth', 'B-team', 'Science fair kit', 5.5, 'delivered')
    ) AS named (customer, destination, crew, contents, weight_kg, status)
) AS v
JOIN customer c ON c.name = v.customer
JOIN planet p ON p.name = v.destination
LEFT JOIN crew cr ON cr.name = v.crew;

-- 480 generated shipments. Pending ones have no crew yet.
INSERT INTO shipment (customer_id, destination_id, crew_id, contents, weight_kg, status, created_at, updated_at)
SELECT
    customer_id,
    destination_id,
    CASE WHEN status = 'pending' THEN NULL ELSE crew_id END,
    contents,
    weight_kg,
    status,
    created,
    least(created + random() * interval '10 days', now())
FROM (
    SELECT
        ids.customer[1 + floor(random() * cardinality(ids.customer))::int] AS customer_id,
        ids.planet[1 + floor(random() * cardinality(ids.planet))::int] AS destination_id,
        ids.crew[1 + floor(random() * cardinality(ids.crew))::int] AS crew_id,
        (ARRAY['Slurm, six-pack', 'Popplers, family size', 'Bachelor Chow', 'Spare robot parts',
               'Dark matter', 'Lightspeed briefs', 'Holophoner', 'Mom''s Old-Fashioned Robot Oil',
               'Brain slug repellent', 'Anchovies', 'Fishy Joe''s gift card', 'Suicide booth coupons',
               'Hypnotoad poster', 'Whalers on the Moon tickets', 'Robot Arms Apartments lease'])[1 + floor(random() * 15)::int] AS contents,
        round((random() * 200)::numeric, 1)::double precision AS weight_kg,
        (ARRAY['pending', 'in_transit', 'delivered', 'delivered', 'delivered', 'lost'])[1 + floor(random() * 6)::int] AS status,
        now() - random() * interval '365 days' AS created
    FROM generate_series(1, 480),
         -- Every id once, so random() above picks a different one per row.
         (SELECT array(SELECT id FROM customer) AS customer,
                 array(SELECT id FROM planet) AS planet,
                 array(SELECT id FROM crew) AS crew) AS ids
) AS generated;

-- Each shipment's history, matching its current status.
INSERT INTO shipment_history (shipment_id, status, note, created_at, updated_at)
SELECT id, 'pending', 'Order received', created_at, created_at FROM shipment;

INSERT INTO shipment_history (shipment_id, status, note, created_at, updated_at)
SELECT id, 'in_transit', 'Picked up', picked_up, picked_up
FROM (
    SELECT id, least(created_at + random() * interval '2 days', updated_at) AS picked_up
    FROM shipment
    WHERE status <> 'pending'
) AS picked;

INSERT INTO shipment_history (shipment_id, status, note, created_at, updated_at)
SELECT id, status, CASE status WHEN 'delivered' THEN 'Delivered' ELSE 'Lost in transit' END, updated_at, updated_at
FROM shipment
WHERE status IN ('delivered', 'lost');
