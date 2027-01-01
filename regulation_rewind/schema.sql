CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE EXTENSION IF NOT EXISTS fuzzystrmatch;  -- how many letters two words differ by
CREATE EXTENSION IF NOT EXISTS pg_trgm;        -- how alike two names look

CREATE TABLE settings (name text PRIMARY KEY, value text NOT NULL);

-- Columns named `sealed` are encrypted by vault.py before they get here.
CREATE TABLE organisations (id text PRIMARY KEY, sealed bytea NOT NULL);  -- its name
CREATE TABLE api_keys (
    sha256     bytea PRIMARY KEY,                  -- never the key itself
    org_id     text NOT NULL REFERENCES organisations ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE regulations (
    key     text PRIMARY KEY,                      -- '12-1026': title and part
    name    text NOT NULL,
    area    text NOT NULL,
    aliases text[] NOT NULL                        -- 'Reg Z', 'TILA'
);
-- The official announcements of changes, from the Federal Register.
CREATE TABLE notices (
    regulation   text NOT NULL REFERENCES regulations ON DELETE CASCADE,
    effective_on date,
    published    date NOT NULL,
    name         text NOT NULL,
    summary      text,
    url          text NOT NULL,
    citation     text
);
CREATE INDEX ON notices (regulation);
-- Every word in the regulations and how often it is used, for correcting spelling.
CREATE TABLE words (word text PRIMARY KEY, uses integer NOT NULL);

-- org_id is NULL for public regulations, and the owner for a company's own policies.
CREATE TABLE sections (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id  text REFERENCES organisations ON DELETE CASCADE,
    kind    text NOT NULL CHECK (kind IN ('rule', 'commentary', 'appendix', 'policy')),
    regulation text REFERENCES regulations,        -- NULL for a policy
    number  text NOT NULL,                         -- '1024.35', or a code for a policy's title
    heading text,
    sealed  bytea,                                 -- a policy's title
    CHECK ((kind = 'policy') = (org_id IS NOT NULL)),
    CHECK ((kind = 'policy') = (regulation IS NULL)),
    CHECK ((kind = 'policy') = (sealed IS NOT NULL AND heading IS NULL)),
    CHECK (kind = 'policy' OR heading IS NOT NULL),
    -- The regulation is included because 12 CFR 1010.1 and 31 CFR 1010.1 could both exist.
    UNIQUE NULLS NOT DISTINCT (org_id, regulation, kind, number)
);

-- The full text of a section over time. The database refuses overlapping versions, so
-- there is only ever one answer to "what did it say on this day?"
CREATE TABLE versions (
    section_id bigint NOT NULL REFERENCES sections ON DELETE CASCADE,
    org_id     text,
    in_force   daterange NOT NULL CHECK (NOT isempty(in_force)),
    text       text,
    sealed     bytea,                              -- instead of text, for a policy
    CHECK ((org_id IS NULL) = (text IS NOT NULL)),
    CHECK ((org_id IS NULL) = (sealed IS NULL)),
    EXCLUDE USING gist (section_id WITH =, in_force WITH &&)
);

-- What is searched in the regulations. Identical text is stored once, with every period it was in force.
-- STORAGE PLAIN keeps vectors inside the row. By default PostgreSQL moves them to a
-- separate area, and fetching each one made search about ten times slower. Comparing every
-- vector then takes about 10 ms for 11,000 passages, so there is no approximate index,
-- which could miss results.
CREATE TABLE passages (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    section_id bigint NOT NULL REFERENCES sections ON DELETE CASCADE,
    paragraph  text NOT NULL,
    text       text NOT NULL,
    in_force   datemultirange NOT NULL CHECK (NOT isempty(in_force)),
    embedding  vector(384) STORAGE PLAIN NOT NULL
);
CREATE INDEX ON passages (section_id);

-- An inverted index for BM25. The weight is worked out when a passage is saved, so a
-- search only adds up numbers.
CREATE TABLE postings (
    term       text NOT NULL,
    passage_id bigint NOT NULL REFERENCES passages ON DELETE CASCADE,
    weight     real NOT NULL,
    PRIMARY KEY (term, passage_id) INCLUDE (weight)
);
CREATE INDEX ON postings (passage_id);
CREATE TABLE terms (term text PRIMARY KEY, idf real NOT NULL);

-- The same for companies' policies. The words and vectors would reveal the text, so they are
-- encrypted too, and private.py searches them.
CREATE TABLE private_passages (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    section_id bigint NOT NULL REFERENCES sections ON DELETE CASCADE,
    org_id     text NOT NULL,
    in_force   datemultirange NOT NULL CHECK (NOT isempty(in_force)),
    sealed     bytea NOT NULL
);
CREATE INDEX ON private_passages (org_id);
CREATE INDEX ON private_passages (section_id);

-- The web app works as this role. It cannot change regulations, and PostgreSQL itself
-- hides other companies' rows, so a forgotten WHERE cannot leak them.
DO $$ BEGIN
    CREATE ROLE strata_app NOLOGIN;
EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL;
END $$;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO strata_app;
-- It cannot list companies or keys. It can only ask which company one key belongs to.
REVOKE ALL ON organisations, api_keys FROM strata_app;
CREATE FUNCTION company_for_key(hash bytea) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS 'SELECT org_id FROM api_keys WHERE sha256 = hash';
REVOKE ALL ON FUNCTION company_for_key FROM PUBLIC;
GRANT EXECUTE ON FUNCTION company_for_key TO strata_app;
GRANT INSERT, UPDATE, DELETE ON sections, versions, private_passages TO strata_app;

DO $$ DECLARE t text; BEGIN
    FOREACH t IN ARRAY ARRAY['sections', 'versions', 'private_passages'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY readable ON %I FOR SELECT TO strata_app USING
            (org_id IS NULL OR org_id = current_setting(''strata.org'', true))', t);
        EXECUTE format('CREATE POLICY own_only ON %I FOR ALL TO strata_app
            USING (org_id = current_setting(''strata.org'', true))
            WITH CHECK (org_id = current_setting(''strata.org'', true))', t);
    END LOOP;
END $$;
