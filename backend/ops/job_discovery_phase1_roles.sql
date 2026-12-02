-- Stage 1 Job Discovery role provisioning.
--
-- Run only with a trusted database administrator in a disposable or
-- separately approved environment. This file does not contain credentials.
-- Passwords are set later by the secret manager.
--
-- Scope:
--   * create/harden isolated runtime and migration roles;
--   * remove unintended memberships/admin options;
--   * grant database/schema access only;
--   * capture the public schema ACL before changing it;
--   * prevent runtime roles from creating schema objects;
--   * apply scoped revokes to Job Discovery objects that already exist.
--
-- It deliberately does NOT transfer table ownership or grant protected-table
-- DML. Those changes belong to later approved stages.

DO $job_discovery_phase1_roles$
DECLARE
    database_owner name;
    table_name text;
    api_role text;
    membership record;
    schema_acl record;
BEGIN
    -- Serialize concurrent provisioning runs.
    PERFORM pg_advisory_xact_lock(
        hashtext('job_discovery_phase1_roles')
    );

    -- Recreate or fully harden every managed role on every invocation.
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'jd_migration_owner'
    ) THEN
        EXECUTE
            'CREATE ROLE jd_migration_owner '
            'NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
            'NOREPLICATION NOBYPASSRLS NOINHERIT';
    END IF;
    EXECUTE
        'ALTER ROLE jd_migration_owner '
        'NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
        'NOREPLICATION NOBYPASSRLS NOINHERIT';

    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'jd_migrator_login'
    ) THEN
        EXECUTE
            'CREATE ROLE jd_migrator_login '
            'LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
            'NOREPLICATION NOBYPASSRLS NOINHERIT';
    END IF;
    EXECUTE
        'ALTER ROLE jd_migrator_login '
        'LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
        'NOREPLICATION NOBYPASSRLS NOINHERIT';

    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'jd_persistence'
    ) THEN
        EXECUTE
            'CREATE ROLE jd_persistence '
            'LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
            'NOREPLICATION NOBYPASSRLS NOINHERIT';
    END IF;
    EXECUTE
        'ALTER ROLE jd_persistence '
        'LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
        'NOREPLICATION NOBYPASSRLS NOINHERIT';

    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'jd_api'
    ) THEN
        EXECUTE
            'CREATE ROLE jd_api '
            'LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
            'NOREPLICATION NOBYPASSRLS NOINHERIT';
    END IF;
    EXECUTE
        'ALTER ROLE jd_api '
        'LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
        'NOREPLICATION NOBYPASSRLS NOINHERIT';

    -- Remove every membership from managed roles except the one explicitly
    -- approved migration path. This prevents inherited privileges from
    -- pre-existing role memberships.
    FOR membership IN
        SELECT member.rolname AS member_name,
               granted.rolname AS granted_name
          FROM pg_auth_members m
          JOIN pg_roles member ON member.oid = m.member
          JOIN pg_roles granted ON granted.oid = m.roleid
         WHERE member.rolname IN (
             'jd_migration_owner',
             'jd_migrator_login',
             'jd_persistence',
             'jd_api'
         )
    LOOP
        IF NOT (
            membership.member_name = 'jd_migrator_login'
            AND membership.granted_name = 'jd_migration_owner'
        ) THEN
            EXECUTE format(
                'REVOKE %I FROM %I',
                membership.granted_name,
                membership.member_name
            );
        END IF;
    END LOOP;

    EXECUTE
        'GRANT jd_migration_owner TO jd_migrator_login';
    EXECUTE
        'REVOKE ADMIN OPTION FOR jd_migration_owner '
        'FROM jd_migrator_login';

    EXECUTE format(
        'GRANT CONNECT ON DATABASE %I TO '
        'jd_migrator_login, jd_persistence, jd_api',
        current_database()
    );

    EXECUTE
        'GRANT USAGE ON SCHEMA public TO '
        'jd_migration_owner, jd_persistence, jd_api';

    -- Refuse to continue if a runtime role owns a protected table. Ownership
    -- would bypass all table privilege and RLS checks.
    IF EXISTS (
        SELECT 1
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_roles r ON r.oid = c.relowner
         WHERE n.nspname = 'public'
           AND c.relname IN (
               'companies',
               'company_career_sources',
               'job_postings',
               'job_scans',
               'job_scan_sources',
               'job_scan_source_attempts',
               'job_scan_idempotency',
               'job_discovery_audit_events'
           )
           AND r.rolname IN (
               'jd_api',
               'jd_persistence',
               'jd_migrator_login'
           )
    ) THEN
        RAISE EXCEPTION
            'A managed runtime role owns a protected Job Discovery table';
    END IF;

    -- Capture the pre-change public schema ACL in an append-only audit table.
    -- ON CONFLICT preserves the first captured state across repeated runs.
    EXECUTE
        'CREATE TABLE IF NOT EXISTS '
        'public.job_discovery_phase1_acl_snapshot ('
        'schema_name text NOT NULL, '
        'grantee oid NOT NULL, '
        'grantee_name text NOT NULL, '
        'grantor oid NOT NULL, '
        'grantor_name text NOT NULL, '
        'privilege_type text NOT NULL, '
        'is_grantable boolean NOT NULL, '
        'captured_at timestamptz NOT NULL DEFAULT clock_timestamp(), '
        'PRIMARY KEY (schema_name, grantee, grantor, privilege_type)'
        ')';

    EXECUTE
        'ALTER TABLE public.job_discovery_phase1_acl_snapshot '
        'OWNER TO jd_migration_owner';

    EXECUTE
        'REVOKE ALL ON TABLE '
        'public.job_discovery_phase1_acl_snapshot '
        'FROM PUBLIC';

    FOR api_role IN
        SELECT rolname
          FROM pg_roles
         WHERE rolname IN (
             'anon',
             'authenticated',
             'jd_api',
             'jd_persistence',
             'jd_migrator_login'
         )
    LOOP
        EXECUTE format(
            'REVOKE ALL ON TABLE '
            'public.job_discovery_phase1_acl_snapshot '
            'FROM %I',
            api_role
        );
    END LOOP;

    IF NOT EXISTS (
        SELECT 1
          FROM public.job_discovery_phase1_acl_snapshot
         WHERE schema_name = 'public'
    ) THEN
        INSERT INTO public.job_discovery_phase1_acl_snapshot (
            schema_name,
            grantee,
            grantee_name,
            grantor,
            grantor_name,
            privilege_type,
            is_grantable
        )
        SELECT
            'public',
            a.grantee,
            COALESCE(g.rolname, 'PUBLIC'),
            a.grantor,
            COALESCE(gr.rolname, 'PUBLIC'),
            a.privilege_type,
            a.is_grantable
          FROM aclexplode(
              (SELECT nspacl FROM pg_namespace WHERE nspname = 'public')
          ) a
          LEFT JOIN pg_roles g ON g.oid = a.grantee
          LEFT JOIN pg_roles gr ON gr.oid = a.grantor
         WHERE a.privilege_type IN ('USAGE', 'CREATE');
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM public.job_discovery_phase1_acl_snapshot
         WHERE schema_name = 'public'
    ) THEN
        RAISE EXCEPTION
            'Could not capture public schema ACL; refusing to change it';
    END IF;

    -- PostgreSQL 14 grants CREATE on public to PUBLIC. Runtime roles must not
    -- inherit that DDL capability. Preserve object creation for the current
    -- database owner and the future Job Discovery migration owner.
    SELECT pg_get_userbyid(datdba)
      INTO database_owner
      FROM pg_database
     WHERE datname = current_database();

    -- Preserve effective CREATE for existing unrelated roles before removing
    -- the PUBLIC grant. PUBLIC applies to every role, so each non-managed,
    -- non-anon/authenticated role needs an explicit replacement grant.
    FOR api_role IN
        SELECT rolname
          FROM pg_roles
         WHERE rolname NOT IN (
             'anon',
             'authenticated',
             'jd_migration_owner',
             'jd_migrator_login',
             'jd_persistence',
             'jd_api'
         )
           AND rolname NOT LIKE 'pg_%'
    LOOP
        EXECUTE format(
            'GRANT CREATE ON SCHEMA public TO %I',
            api_role
        );
    END LOOP;

    EXECUTE 'REVOKE CREATE ON SCHEMA public FROM PUBLIC';
    EXECUTE format(
        'GRANT CREATE ON SCHEMA public TO %I',
        database_owner
    );
    EXECUTE
        'GRANT CREATE ON SCHEMA public TO jd_migration_owner';

    EXECUTE
        'REVOKE CREATE ON SCHEMA public '
        'FROM jd_persistence, jd_api';

    -- Scoped revokes for existing Job Discovery objects. These statements are
    -- conditional so the role provisioning can run before later migrations.
    FOR table_name IN
        SELECT name
          FROM unnest(ARRAY[
              'companies',
              'company_career_sources',
              'job_postings',
              'job_scans',
              'job_scan_sources',
              'job_scan_source_attempts',
              'job_scan_idempotency',
              'job_discovery_audit_events'
          ]) AS name
         WHERE to_regclass(format('public.%I', name)) IS NOT NULL
    LOOP
        EXECUTE format(
            'REVOKE ALL ON TABLE public.%I FROM PUBLIC',
            table_name
        );
        EXECUTE format(
            'REVOKE ALL ON TABLE public.%I '
            'FROM jd_api, jd_persistence, jd_migrator_login',
            table_name
        );

        FOR api_role IN
            SELECT rolname
              FROM pg_roles
             WHERE rolname IN ('anon', 'authenticated')
        LOOP
            EXECUTE format(
                'REVOKE ALL ON TABLE public.%I FROM %I',
                table_name,
                api_role
            );
        END LOOP;
    END LOOP;

    IF to_regprocedure(
        'public.job_discovery_enforce_source_deadline()'
    ) IS NOT NULL THEN
        EXECUTE
            'REVOKE ALL ON FUNCTION '
            'public.job_discovery_enforce_source_deadline() '
            'FROM PUBLIC';

        FOR api_role IN
            SELECT rolname
              FROM pg_roles
             WHERE rolname IN ('anon', 'authenticated')
        LOOP
            EXECUTE format(
                'REVOKE ALL ON FUNCTION '
                'public.job_discovery_enforce_source_deadline() '
                'FROM %I',
                api_role
            );
        END LOOP;
    END IF;
END
$job_discovery_phase1_roles$;
