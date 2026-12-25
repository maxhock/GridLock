-- The InfDB tables the client reads: names, column types and keys as created by
-- pylovo 1.2 (config_table_structure.py) and, for the time series, by ro-heat
-- (timedata.py, its variant without TimescaleDB). Left out: PostGIS columns, most
-- columns the client does not read, and references to tables it does not read.
CREATE SCHEMA pylovo;
CREATE SCHEMA ro_heat;

CREATE TABLE pylovo.version (
    version_id varchar(10) PRIMARY KEY,
    version_comment varchar,
    created_at timestamptz NOT NULL DEFAULT now(),
    generation_parameters jsonb
);
CREATE TABLE pylovo.grid_result (
    grid_result_id serial PRIMARY KEY,
    version_id varchar(10) NOT NULL REFERENCES pylovo.version,
    kcid integer NOT NULL,
    bcid integer NOT NULL,
    plz integer NOT NULL,
    transformer_rated_power bigint,
    grid json,
    UNIQUE (version_id, kcid, bcid, plz),
    UNIQUE (version_id, grid_result_id)
);
CREATE TABLE pylovo.consumer_categories (
    consumer_category_id integer PRIMARY KEY,
    definition varchar(30) UNIQUE NOT NULL,
    peak_load double precision,
    yearly_consumption double precision,
    peak_load_per_m2 double precision,
    yearly_consumption_per_m2 double precision,
    sim_factor double precision NOT NULL
);
CREATE TABLE pylovo.buildings_result (
    version_id varchar(10) NOT NULL,
    objectid text NOT NULL,
    grid_result_id bigint NOT NULL,
    floor_area double precision,
    floor_number integer,
    residential_floor_area double precision,
    nonresidential_floor_area double precision,
    nonresidential_use varchar(30),
    type varchar(30),
    occupants integer,
    households integer,
    residential_peak_load_in_kw double precision,
    nonresidential_peak_load_in_kw double precision,
    nonresidential_mv_direct boolean NOT NULL DEFAULT false,
    peak_load_in_kw double precision,
    vertice_id integer,
    connection_point integer,
    agg_connection_point integer,
    load_class text,
    PRIMARY KEY (version_id, objectid),
    FOREIGN KEY (version_id, grid_result_id)
        REFERENCES pylovo.grid_result (version_id, grid_result_id)
);
CREATE TABLE ro_heat.entise_ts_metadata (
    id serial PRIMARY KEY,
    name text,
    description text,
    grid_id text,
    type text,
    unit text,
    changelog integer,
    objectid text,
    source text
);
CREATE UNIQUE INDEX entise_ts_metadata_uniq
    ON ro_heat.entise_ts_metadata (name, objectid, source);
CREATE TABLE ro_heat.entise_ts_data (
    ts_metadata_id integer,
    time timestamptz,
    value double precision
);
CREATE INDEX entise_ts_data_idx
    ON ro_heat.entise_ts_data (ts_metadata_id, time DESC);
