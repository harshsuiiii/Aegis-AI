"""release_checks"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade() -> None:
    op.create_table(
        "release_checks",
        sa.Column("baseline", sa.Uuid(), nullable=False),
        sa.Column("candidate", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "baseline", "version_id"],
            ["runs.project_id", "runs.id", "runs.version_id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "candidate", "version_id"],
            ["runs.project_id", "runs.id", "runs.version_id"],
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("release_checks")
