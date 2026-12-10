"""A menu preview task needs no session application (fork only).

`transcode_tasks.session_application_id` becomes nullable: a `menu_preview`
row is written without one, so a disc's menu is read at stop 2, before any
session is chosen. Its job is found through its source track (the job's
`disc_menu` track). Every other kind still has an application.

Downgrade deletes the rows with no application (menu previews only; the job
page can ask for another) before the column is NOT NULL again.

Revision ID: 0057_menu_preview_no_application
Revises: 0056_merge_upstream_2026_11
Create Date: 2026-11-17
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0057_menu_preview_no_application"
down_revision: Union[str, None] = "0056_merge_upstream_2026_11"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("transcode_tasks", "session_application_id", existing_type=sa.String(), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM transcode_tasks WHERE session_application_id IS NULL")
    op.alter_column("transcode_tasks", "session_application_id", existing_type=sa.String(), nullable=False)
