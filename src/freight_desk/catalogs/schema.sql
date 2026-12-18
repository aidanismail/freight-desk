CREATE SCHEMA IF NOT EXISTS freight_catalog;

CREATE TABLE IF NOT EXISTS freight_catalog.imports (
    digest text PRIMARY KEY,
    provider text NOT NULL,
    reference text NOT NULL,
    observed_on date,
    edition text,
    imported_at timestamptz NOT NULL DEFAULT now(),
    CHECK (observed_on IS NOT NULL OR edition IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS freight_catalog.ports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code text NOT NULL UNIQUE,
    name text NOT NULL,
    country text NOT NULL,
    locode text UNIQUE,
    djpl_code text UNIQUE,
    longitude numeric CHECK (longitude BETWEEN -180 AND 180),
    latitude numeric CHECK (latitude BETWEEN -90 AND 90),
    aliases text[] NOT NULL,
    channel_draft_m numeric CHECK (channel_draft_m > 0),
    routing jsonb,
    source_record_id text,
    import_digest text NOT NULL REFERENCES freight_catalog.imports(digest),
    CHECK ((longitude IS NULL) = (latitude IS NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS routing_port_name
ON freight_catalog.ports (lower(routing->>'name'), lower(routing->>'country'))
WHERE routing IS NOT NULL;

CREATE TABLE IF NOT EXISTS freight_catalog.terminals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    port_id uuid NOT NULL REFERENCES freight_catalog.ports(id) ON DELETE CASCADE,
    code text NOT NULL,
    name text NOT NULL,
    import_digest text NOT NULL REFERENCES freight_catalog.imports(digest),
    UNIQUE (port_id, code)
);

CREATE TABLE IF NOT EXISTS freight_catalog.berths (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    terminal_id uuid NOT NULL REFERENCES freight_catalog.terminals(id) ON DELETE CASCADE,
    code text NOT NULL,
    name text NOT NULL,
    max_draft_m numeric CHECK (max_draft_m > 0),
    import_digest text NOT NULL REFERENCES freight_catalog.imports(digest),
    UNIQUE (terminal_id, code)
);

CREATE TABLE IF NOT EXISTS freight_catalog.commodities (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code text NOT NULL UNIQUE,
    name text NOT NULL,
    aliases text[] NOT NULL,
    kind text NOT NULL CHECK (kind IN ('dry_bulk', 'liquid_bulk', 'breakbulk')),
    grade text,
    cargo_form text,
    imsbc_name text,
    imsbc_group text CHECK (imsbc_group IN ('A', 'B', 'C', 'A+B')),
    sf_min_m3_mt numeric CHECK (sf_min_m3_mt > 0),
    sf_max_m3_mt numeric CHECK (sf_max_m3_mt >= sf_min_m3_mt),
    density_mt_m3 numeric CHECK (density_mt_m3 > 0),
    density_basis text,
    packaging text,
    piece_weight_mt numeric CHECK (piece_weight_mt > 0),
    piece_length_m numeric CHECK (piece_length_m > 0),
    piece_width_m numeric CHECK (piece_width_m > 0),
    piece_height_m numeric CHECK (piece_height_m > 0),
    estimator_key text UNIQUE,
    source_record_id text,
    import_digest text NOT NULL REFERENCES freight_catalog.imports(digest),
    CHECK ((sf_min_m3_mt IS NULL) = (sf_max_m3_mt IS NULL)),
    CHECK (kind <> 'liquid_bulk' OR code = 'ammonia')
);

CREATE TABLE IF NOT EXISTS freight_catalog.vessels (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code text NOT NULL UNIQUE,
    name text NOT NULL,
    aliases text[] NOT NULL,
    kind text NOT NULL CHECK (kind IN ('Handysize', 'Supramax', 'SR', 'Handy SR', 'Tug', 'Barge')),
    flag text,
    imo text UNIQUE,
    mmsi text UNIQUE,
    registration_authority text,
    registration_number text,
    dwt_mt numeric CHECK (dwt_mt > 0),
    owner text,
    operator text,
    source_record_id text,
    import_digest text NOT NULL REFERENCES freight_catalog.imports(digest),
    UNIQUE (registration_authority, registration_number),
    CHECK ((registration_authority IS NULL) = (registration_number IS NULL)),
    CHECK (kind NOT IN ('Tug', 'Barge') OR
           (registration_authority IS NOT NULL AND registration_authority = 'DJPL'))
);

CREATE TABLE IF NOT EXISTS freight_catalog.calculation_documents (
    name text PRIMARY KEY,
    payload jsonb NOT NULL,
    import_digest text NOT NULL REFERENCES freight_catalog.imports(digest)
);
