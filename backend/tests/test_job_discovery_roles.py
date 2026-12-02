"""Stage 1 disposable PostgreSQL role and privilege tests."""

from __future__ import annotations

from pathlib import Path
import os
from uuid import uuid4

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.pool import NullPool

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROLE_SQL = BACKEND_DIR / "ops" / "job_discovery_phase1_roles.sql"
ROLLBACK_SQL = (
    BACKEND_DIR / "ops" / "job_discovery_phase1_roles_rollback.sql"
)
ADMIN_URL = os.getenv("JOB_DISCOVERY_PG_ADMIN_URL")

pytestmark = pytest.mark.skipif(
    not ADMIN_URL,
    reason="JOB_DISCOVERY_PG_ADMIN_URL is not configured",
)


@pytest.fixture(scope="module")
def stage1_db():
    assert ADMIN_URL is not None
    engine = create_engine(ADMIN_URL, poolclass=NullPool)
    with engine.begin() as connection:
        _apply_sql(connection, ROLE_SQL)
    yield engine
    engine.dispose()


def _role_engine(role: str):
    assert ADMIN_URL is not None
    url = make_url(ADMIN_URL).set(username=role, password=None)
    return create_engine(url, poolclass=NullPool)


def _query_one(engine, statement: str, parameter=None):
    with engine.connect() as connection:
        return connection.execute(text(statement), parameter or {}).scalar_one()


def _apply_sql(connection, path: Path):
    # psycopg treats percent signs as placeholders when raw SQL is executed.
    # Double them for the SQLAlchemy/psycopg test path; psql consumes the
    # original file without this escaping.
    connection.exec_driver_sql(path.read_text().replace("%", "%%"))


def test_role_attributes_and_membership(stage1_db):
    rows = {
        row.rolname: row
        for row in _query(
            stage1_db,
            """
            SELECT rolname, rolsuper, rolcreatedb, rolcreaterole,
                   rolcanlogin, rolinherit, rolbypassrls
            FROM pg_roles
            WHERE rolname IN (
                'jd_migration_owner',
                'jd_migrator_login',
                'jd_persistence',
                'jd_api'
            )
            """,
        )
    }
    assert set(rows) == {
        "jd_migration_owner",
        "jd_migrator_login",
        "jd_persistence",
        "jd_api",
    }
    assert rows["jd_migration_owner"].rolcanlogin is False
    assert rows["jd_migration_owner"].rolinherit is False
    assert rows["jd_migrator_login"].rolcanlogin is True
    assert rows["jd_migrator_login"].rolinherit is False
    assert rows["jd_persistence"].rolcanlogin is True
    assert rows["jd_persistence"].rolinherit is False
    assert rows["jd_api"].rolcanlogin is True
    assert rows["jd_api"].rolinherit is False
    for row in rows.values():
        assert row.rolsuper is False
        assert row.rolcreatedb is False
        assert row.rolcreaterole is False
        assert row.rolbypassrls is False

    assert _query_one(
        stage1_db,
        """
        SELECT count(*)
        FROM pg_auth_members m
        JOIN pg_roles member ON member.oid = m.member
        JOIN pg_roles granted ON granted.oid = m.roleid
        WHERE member.rolname = 'jd_migrator_login'
          AND granted.rolname = 'jd_migration_owner'
        """,
    ) == 1


def _query(engine, statement: str):
    with engine.connect() as connection:
        return connection.execute(text(statement)).all()


def test_pre_existing_privileged_roles_are_hardened(stage1_db):
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(
            "ALTER ROLE jd_api LOGIN SUPERUSER CREATEDB CREATEROLE "
            "REPLICATION BYPASSRLS INHERIT"
        )
        _apply_sql(connection, ROLE_SQL)
        row = connection.execute(
            text(
                """
                SELECT rolsuper, rolcreatedb, rolcreaterole,
                       rolcanlogin, rolinherit, rolreplication,
                       rolbypassrls
                FROM pg_roles
                WHERE rolname = 'jd_api'
                """
            )
        ).one()
        assert row.rolsuper is False
        assert row.rolcreatedb is False
        assert row.rolcreaterole is False
        assert row.rolcanlogin is True
        assert row.rolinherit is False
        assert row.rolreplication is False
        assert row.rolbypassrls is False


def test_unexpected_memberships_and_admin_options_are_removed(stage1_db):
    extra = f"stage1_extra_{uuid4().hex}"
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(
            f'CREATE ROLE "{extra}" NOLOGIN'
        )
        connection.exec_driver_sql(
            f'GRANT "{extra}" TO jd_migrator_login WITH ADMIN OPTION'
        )
        connection.exec_driver_sql(
            "GRANT jd_migration_owner TO jd_migrator_login "
            "WITH ADMIN OPTION"
        )
        connection.exec_driver_sql(
            f'GRANT "{extra}" TO jd_api'
        )
        _apply_sql(connection, ROLE_SQL)
        memberships = connection.execute(
            text(
                """
                SELECT member.rolname AS member_name,
                       granted.rolname AS granted_name,
                       m.admin_option
                FROM pg_auth_members m
                JOIN pg_roles member ON member.oid = m.member
                JOIN pg_roles granted ON granted.oid = m.roleid
                WHERE member.rolname IN (
                    'jd_migration_owner',
                    'jd_migrator_login',
                    'jd_persistence',
                    'jd_api'
                )
                """
            )
        ).all()
        assert len(memberships) == 1
        assert memberships[0].member_name == "jd_migrator_login"
        assert memberships[0].granted_name == "jd_migration_owner"
        assert memberships[0].admin_option is False


def test_role_sql_is_idempotent(stage1_db):
    with stage1_db.begin() as connection:
        before = connection.execute(
            text(
                """
                SELECT count(*)
                FROM public.job_discovery_phase1_acl_snapshot
                WHERE schema_name = 'public'
                """
            )
        ).scalar_one()
        _apply_sql(connection, ROLE_SQL)
        _apply_sql(connection, ROLE_SQL)
        after = connection.execute(
            text(
                """
                SELECT count(*)
                FROM public.job_discovery_phase1_acl_snapshot
                WHERE schema_name = 'public'
                """
            )
        ).scalar_one()
        assert before == after


def test_public_acl_snapshot_is_restored_exactly(stage1_db):
    with stage1_db.begin() as connection:
        original_create = connection.execute(
            text(
                """
                SELECT grantee, is_grantable
                FROM public.job_discovery_phase1_acl_snapshot
                WHERE schema_name = 'public'
                  AND privilege_type = 'CREATE'
                ORDER BY grantee
                """
            )
        ).all()
        assert original_create
        _apply_sql(connection, ROLLBACK_SQL)
        restored_create = connection.execute(
            text(
                """
                SELECT a.grantee, a.is_grantable
                FROM aclexplode(
                    (SELECT nspacl FROM pg_namespace
                     WHERE nspname = 'public')
                ) a
                WHERE a.privilege_type = 'CREATE'
                ORDER BY a.grantee
                """
            )
        ).all()
        assert [(r.grantee, r.is_grantable) for r in restored_create] == [
            (r.grantee, r.is_grantable) for r in original_create
        ]
        # Reapply the hardened state for subsequent tests.
        _apply_sql(connection, ROLE_SQL)


def test_existing_table_grants_are_revoked(stage1_db):
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE public.companies (id integer)"
        )
        connection.exec_driver_sql(
            "GRANT ALL ON TABLE public.companies "
            "TO jd_api, jd_persistence, jd_migrator_login"
        )
        _apply_sql(connection, ROLE_SQL)
        for role in ("jd_api", "jd_persistence", "jd_migrator_login"):
            assert connection.execute(
                text(
                    """
                    SELECT has_table_privilege(
                        CAST(:role AS name),
                        'public.companies',
                        'SELECT'
                    )
                    """
                ),
                {"role": role},
            ).scalar_one() is False
        connection.exec_driver_sql("DROP TABLE public.companies")


def test_existing_protected_table_ownership_fails_closed(stage1_db):
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE public.companies (id integer)"
        )
        connection.exec_driver_sql(
            "ALTER TABLE public.companies OWNER TO jd_api"
        )
    try:
        with pytest.raises(Exception):
            with stage1_db.begin() as connection:
                _apply_sql(connection, ROLE_SQL)
    finally:
        with stage1_db.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE public.companies OWNER TO postgres"
            )
            connection.exec_driver_sql("DROP TABLE public.companies")


def test_snapshot_owned_by_migration_owner(stage1_db):
    owner = _query_one(
        stage1_db,
        """
        SELECT pg_get_userbyid(relowner)
        FROM pg_class
        WHERE oid =
          'public.job_discovery_phase1_acl_snapshot'::regclass
        """,
    )
    assert owner == "jd_migration_owner"


def test_snapshot_is_not_readable_by_runtime_roles(stage1_db):
    for role in ("jd_api", "jd_persistence", "jd_migrator_login"):
        engine = _role_engine(role)
        try:
            with engine.connect() as connection:
                with pytest.raises(ProgrammingError):
                    connection.exec_driver_sql(
                        "SELECT * FROM "
                        "public.job_discovery_phase1_acl_snapshot"
                    )
        finally:
            engine.dispose()


def test_snapshot_captures_grantor_identity(stage1_db):
    with stage1_db.begin() as connection:
        rows = connection.execute(
            text(
                """
                SELECT grantee, grantor, privilege_type
                FROM public.job_discovery_phase1_acl_snapshot
                WHERE schema_name = 'public'
                  AND privilege_type = 'CREATE'
                """
            )
        ).all()
        assert rows
        assert all(row.grantor is not None for row in rows)
        assert len({
            (row.grantee, row.grantor, row.privilege_type)
            for row in rows
        }) == len(rows)


def test_concurrent_provisioning_is_serialized(stage1_db):
    def apply():
        with stage1_db.connect() as connection:
            _apply_sql(connection, ROLE_SQL)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(apply) for _ in range(2)]
        for future in futures:
            future.result(timeout=10)
    with stage1_db.connect() as connection:
        assert connection.execute(
            text(
                "SELECT count(*) FROM pg_roles "
                "WHERE rolname IN ('jd_api', 'jd_persistence', "
                "'jd_migrator_login', 'jd_migration_owner')"
            )
        ).scalar_one() == 4


def test_role_sql_transaction_atomicity(stage1_db):
    with stage1_db.connect() as connection:
        before = connection.execute(
            text(
                "SELECT nspacl::text FROM pg_namespace "
                "WHERE nspname = 'public'"
            )
        ).scalar_one()
        connection.rollback()
        transaction = connection.begin()
        _apply_sql(connection, ROLE_SQL)
        transaction.rollback()
        after = connection.execute(
            text(
                "SELECT nspacl::text FROM pg_namespace "
                "WHERE nspname = 'public'"
            )
        ).scalar_one()
        assert before == after


def test_runtime_roles_have_no_schema_create(stage1_db):
    for role in ("jd_api", "jd_persistence"):
        assert _query_one(
            stage1_db,
            """
            SELECT has_schema_privilege(
                CAST(:role AS name), 'public', 'CREATE'
            )
            """,
            {"role": role},
        ) is False


def test_database_owner_retains_schema_create(stage1_db):
    owner = _query_one(
        stage1_db,
        """
        SELECT pg_get_userbyid(datdba)
        FROM pg_database
        WHERE datname = current_database()
        """,
    )
    assert _query_one(
        stage1_db,
        """
        SELECT has_schema_privilege(
            CAST(:owner AS name), 'public', 'CREATE'
        )
        """,
        {"owner": owner},
    ) is True


def test_acl_restore_for_custom_starting_acl(stage1_db):
    role = f"stage1_acl_extra_{uuid4().hex}"
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(
            f'CREATE ROLE "{role}" NOLOGIN'
        )
        connection.exec_driver_sql(
            f'GRANT CREATE ON SCHEMA public TO "{role}"'
        )
        connection.exec_driver_sql(
            "TRUNCATE public.job_discovery_phase1_acl_snapshot"
        )
        _apply_sql(connection, ROLE_SQL)
        assert connection.execute(
            text(
                """
                SELECT has_schema_privilege(
                    CAST(:role AS name), 'public', 'CREATE'
                )
                """
            ),
            {"role": role},
        ).scalar_one() is True
        captured = connection.execute(
            text(
                """
                SELECT count(*)
                FROM public.job_discovery_phase1_acl_snapshot
                WHERE schema_name = 'public'
                  AND privilege_type = 'CREATE'
                  AND grantee_name = :role
                """
            ),
            {"role": role},
        ).scalar_one()
        assert captured == 1
        _apply_sql(connection, ROLLBACK_SQL)
        assert connection.execute(
            text(
                """
                SELECT has_schema_privilege(
                    CAST(:role AS name), 'public', 'CREATE'
                )
                """
            ),
            {"role": role},
        ).scalar_one() is True
        connection.exec_driver_sql(
            f'REVOKE CREATE ON SCHEMA public FROM "{role}"'
        )
        connection.exec_driver_sql(
            "TRUNCATE public.job_discovery_phase1_acl_snapshot"
        )
        _apply_sql(connection, ROLE_SQL)


def test_snapshot_captures_multiple_grantors(stage1_db):
    grantor = f"stage1_grantor_{uuid4().hex}"
    grantee = f"stage1_grantee_{uuid4().hex}"
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(f'CREATE ROLE "{grantor}" NOLOGIN')
        connection.exec_driver_sql(f'CREATE ROLE "{grantee}" NOLOGIN')
        connection.exec_driver_sql(
            f'GRANT CREATE ON SCHEMA public TO "{grantor}" '
            'WITH GRANT OPTION'
        )
        connection.exec_driver_sql(
            f'GRANT CREATE ON SCHEMA public TO "{grantee}"'
        )
        connection.exec_driver_sql(f'SET ROLE "{grantor}"')
        connection.exec_driver_sql(
            f'GRANT CREATE ON SCHEMA public TO "{grantee}"'
        )
        connection.exec_driver_sql("RESET ROLE")
        connection.exec_driver_sql(
            "TRUNCATE public.job_discovery_phase1_acl_snapshot"
        )
        _apply_sql(connection, ROLE_SQL)
        grantors = connection.execute(
            text(
                """
                SELECT count(DISTINCT grantor)
                FROM public.job_discovery_phase1_acl_snapshot
                WHERE schema_name = 'public'
                  AND privilege_type = 'CREATE'
                  AND grantee_name = :grantee
                """
            ),
            {"grantee": grantee},
        ).scalar_one()
        assert grantors >= 2


def test_rollback_fails_closed_without_snapshot(stage1_db):
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE public.job_discovery_phase1_acl_snapshot "
            "RENAME TO job_discovery_phase1_acl_snapshot_saved"
        )
    try:
        with pytest.raises(Exception):
            with stage1_db.begin() as connection:
                _apply_sql(connection, ROLLBACK_SQL)
    finally:
        with stage1_db.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE job_discovery_phase1_acl_snapshot_saved "
                "RENAME TO job_discovery_phase1_acl_snapshot"
            )


def test_scoped_revoke_removes_public_table_privileges(stage1_db):
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE public.companies (id integer)"
        )
        connection.exec_driver_sql(
            "GRANT ALL ON TABLE public.companies TO PUBLIC"
        )
        _apply_sql(connection, ROLE_SQL)
        public_grants = connection.execute(
            text(
                """
                SELECT count(*)
                FROM pg_class c,
                     aclexplode(c.relacl) a
                WHERE c.oid = 'public.companies'::regclass
                  AND a.grantee = 0
                """
            )
        ).scalar_one()
        assert public_grants == 0
        connection.exec_driver_sql("DROP TABLE public.companies")


def test_scoped_revoke_denies_supabase_roles(stage1_db):
    with stage1_db.begin() as connection:
        connection.exec_driver_sql(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT 1 FROM pg_roles "
            "WHERE rolname = 'anon') THEN "
            "CREATE ROLE anon NOLOGIN; "
            "END IF; "
            "IF NOT EXISTS (SELECT 1 FROM pg_roles "
            "WHERE rolname = 'authenticated') THEN "
            "CREATE ROLE authenticated NOLOGIN; "
            "END IF; "
            "END $$"
        )
        connection.exec_driver_sql(
            "CREATE TABLE public.companies (id integer)"
        )
        connection.exec_driver_sql(
            "GRANT SELECT ON TABLE public.companies TO anon, authenticated"
        )
        _apply_sql(connection, ROLE_SQL)
        for role in ("anon", "authenticated", "jd_api"):
            assert connection.execute(
                text(
                    """
                    SELECT has_table_privilege(
                        CAST(:role AS name),
                        'public.companies',
                        'SELECT'
                    )
                    """
                ),
                {"role": role},
            ).scalar_one() is False
        connection.exec_driver_sql("DROP TABLE public.companies")
        # Leave anon/authenticated in place. They may be pre-existing
        # Supabase roles; the disposable database is removed by the harness.


def test_jd_api_cannot_create_objects_or_roles(stage1_db):
    engine = _role_engine("jd_api")
    try:
        with engine.connect() as connection:
            with pytest.raises(ProgrammingError):
                connection.exec_driver_sql(
                    f"CREATE TABLE public.jd_api_probe_{uuid4().hex} "
                    "(id integer)"
                )
            connection.rollback()
            with pytest.raises(ProgrammingError):
                connection.exec_driver_sql(
                    f"CREATE ROLE jd_api_role_probe_{uuid4().hex}"
                )
            connection.rollback()
    finally:
        engine.dispose()


def test_jd_persistence_cannot_create_objects(stage1_db):
    engine = _role_engine("jd_persistence")
    try:
        with engine.connect() as connection:
            with pytest.raises(ProgrammingError):
                connection.exec_driver_sql(
                    f"CREATE TABLE public.jd_persistence_probe_{uuid4().hex} "
                    "(id integer)"
                )
    finally:
        engine.dispose()


def test_migration_login_requires_set_role(stage1_db):
    engine = _role_engine("jd_migrator_login")
    probe = f"jd_migration_probe_{uuid4().hex}"
    try:
        with engine.connect() as connection:
            with pytest.raises(ProgrammingError):
                connection.exec_driver_sql(
                    f"CREATE TABLE public.{probe} (id integer)"
                )
            connection.rollback()

            connection.exec_driver_sql("SET ROLE jd_migration_owner")
            connection.exec_driver_sql(
                f"CREATE TABLE public.{probe} (id integer)"
            )
            connection.exec_driver_sql(f"DROP TABLE public.{probe}")
            connection.exec_driver_sql("RESET ROLE")
    finally:
        engine.dispose()
