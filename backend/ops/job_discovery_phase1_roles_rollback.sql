-- Restore the public schema CREATE privileges captured by
-- job_discovery_phase1_roles.sql.
--
-- This restores the exact grantee/privilege/grant-option state for CREATE.
-- Grantor names are preserved in the snapshot for audit, but PostgreSQL 14
-- does not provide a portable GRANTED BY clause; the restoration executor is
-- the granting role. Run only with a trusted database administrator.
--
-- This script refuses to run if the snapshot is missing or empty.

DO $job_discovery_phase1_rollback$
DECLARE
    current_acl record;
    snapshot record;
    target text;
BEGIN
    IF to_regclass(
        'public.job_discovery_phase1_acl_snapshot'
    ) IS NULL THEN
        RAISE EXCEPTION
            'ACL snapshot table is missing; refusing to restore';
    END IF;

    IF NOT EXISTS (
        SELECT 1
          FROM public.job_discovery_phase1_acl_snapshot
         WHERE schema_name = 'public'
    ) THEN
        RAISE EXCEPTION
            'ACL snapshot is empty; refusing to restore';
    END IF;

    -- Remove CREATE from every current grantee, including PUBLIC.
    FOR current_acl IN
        SELECT DISTINCT a.grantee
          FROM aclexplode(
              (SELECT nspacl FROM pg_namespace WHERE nspname = 'public')
          ) a
         WHERE a.privilege_type = 'CREATE'
    LOOP
        IF current_acl.grantee = 0 THEN
            target := 'PUBLIC';
        ELSE
            SELECT quote_ident(rolname)
              INTO target
              FROM pg_roles
             WHERE oid = current_acl.grantee;
        END IF;

        IF target IS NOT NULL THEN
            EXECUTE format(
                'REVOKE CREATE ON SCHEMA public FROM %s',
                target
            );
        END IF;
    END LOOP;

    -- Reapply exactly the original CREATE grants and grant options.
    FOR snapshot IN
        SELECT *
          FROM public.job_discovery_phase1_acl_snapshot
         WHERE schema_name = 'public'
           AND privilege_type = 'CREATE'
         ORDER BY grantee, privilege_type
    LOOP
        IF snapshot.grantee = 0 THEN
            target := 'PUBLIC';
        ELSE
            SELECT quote_ident(rolname)
              INTO target
              FROM pg_roles
             WHERE oid = snapshot.grantee;
        END IF;

        IF target IS NULL THEN
            RAISE EXCEPTION
                'Snapshot grantee % no longer exists; refusing partial restore',
                snapshot.grantee_name;
        END IF;

        EXECUTE format(
            'GRANT CREATE ON SCHEMA public TO %s%s',
            target,
            CASE WHEN snapshot.is_grantable
                 THEN ' WITH GRANT OPTION'
                 ELSE ''
            END
        );
    END LOOP;
END
$job_discovery_phase1_rollback$;
