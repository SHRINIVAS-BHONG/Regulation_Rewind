-- People, sign-ins and the activity log. Everything personal is in `sealed`, encrypted by vault.py.
CREATE TABLE people (
    id        text PRIMARY KEY,
    org_id    text NOT NULL REFERENCES organisations ON DELETE CASCADE,
    email_tag text NOT NULL UNIQUE,                -- a keyed code for the email, not the email
    role      text NOT NULL CHECK (role IN ('viewer', 'editor', 'admin')),
    last_code bigint NOT NULL DEFAULT 0,           -- a two-step code works once
    sealed    bytea NOT NULL,                      -- name, email, password hash, two-step secret
    joined_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON people (org_id);

-- One row per signed-in browser. Only hashes of its refresh tokens are kept.
CREATE TABLE sessions (
    id         text PRIMARY KEY,
    org_id     text NOT NULL REFERENCES organisations ON DELETE CASCADE,
    person_id  text NOT NULL REFERENCES people ON DELETE CASCADE,
    token      bytea NOT NULL,
    previous   bytea,                              -- the token before, to notice a stolen one
    stay       boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    used_at    timestamptz NOT NULL DEFAULT now(),
    sealed     bytea NOT NULL                      -- the kind of browser
);
CREATE INDEX ON sessions (person_id);

-- Single-use links: to join a company or, with a person, to choose a new password.
CREATE TABLE invites (
    id         text PRIMARY KEY,
    org_id     text NOT NULL REFERENCES organisations ON DELETE CASCADE,
    person_id  text REFERENCES people ON DELETE CASCADE,
    token      bytea NOT NULL UNIQUE,
    role       text NOT NULL CHECK (role IN ('viewer', 'editor', 'admin')),
    expires_at timestamptz NOT NULL,
    sealed     bytea NOT NULL                      -- the email address
);
CREATE INDEX ON invites (org_id);

CREATE TABLE activity (
    id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id text NOT NULL REFERENCES organisations ON DELETE CASCADE,
    at     timestamptz NOT NULL DEFAULT now(),
    sealed bytea NOT NULL                          -- who did what
);
CREATE INDEX ON activity (org_id, id DESC);

GRANT SELECT, INSERT, UPDATE, DELETE ON people, sessions, invites TO strata_app;
GRANT SELECT, INSERT ON activity TO strata_app;    -- the app cannot edit or delete history
GRANT SELECT, INSERT, DELETE ON organisations TO strata_app;  -- only its own row, see below

DO $$ DECLARE t text; BEGIN
    FOREACH t IN ARRAY ARRAY['people', 'sessions', 'invites', 'activity'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY own_only ON %I FOR ALL TO strata_app
            USING (org_id = current_setting(''strata.org'', true))
            WITH CHECK (org_id = current_setting(''strata.org'', true))', t);
    END LOOP;
END $$;
ALTER TABLE organisations ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_only ON organisations FOR ALL TO strata_app
    USING (id = current_setting('strata.org', true))
    WITH CHECK (id = current_setting('strata.org', true));

-- Before a sign-in the app does not know the company, so it cannot see any of these rows.
-- Each function answers one question about one exact value, and nothing can be listed.
CREATE FUNCTION company_for_email(tag text) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS 'SELECT org_id FROM people WHERE email_tag = tag';
CREATE FUNCTION company_for_session(session text) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS 'SELECT org_id FROM sessions WHERE id = session';
CREATE FUNCTION company_for_invite(hash bytea) RETURNS text
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
    AS 'SELECT org_id FROM invites WHERE token = hash';
REVOKE ALL ON FUNCTION company_for_email, company_for_session, company_for_invite FROM PUBLIC;
GRANT EXECUTE ON FUNCTION company_for_email, company_for_session, company_for_invite TO strata_app;
