"""0057_menu_preview_no_application: a menu preview task needs no session application (fork only)."""

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://x:x@localhost/x")
os.environ.setdefault("ARM_SERVICE_TOKEN", "tok-service")

from tests.test_migration_chain import _render_sql  # noqa: E402

_PARENT = "0056_merge_upstream_2026_11"
_REV = "0057_menu_preview_no_application"


def test_0057_upgrade_makes_the_application_link_nullable() -> None:
    sql = _render_sql(_PARENT, _REV)
    assert "ALTER TABLE transcode_tasks ALTER COLUMN session_application_id DROP NOT NULL" in sql


def test_0057_downgrade_drops_the_rows_without_one_then_requires_it() -> None:
    sql = _render_sql(_REV, _PARENT, downgrade=True)
    delete = sql.index("DELETE FROM transcode_tasks WHERE session_application_id IS NULL")
    required = sql.index("ALTER TABLE transcode_tasks ALTER COLUMN session_application_id SET NOT NULL")
    assert delete < required
