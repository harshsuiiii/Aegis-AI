"""policies"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.create_table(
        "policies",
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "version"),
    )
    op.execute(
        "CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON policies FOR EACH ROW EXECUTE FUNCTION prevent_snapshot_change()"
    )
    op.add_column("traces", sa.Column("policy_version", sa.Integer(), nullable=True))
    op.add_column("traces", sa.Column("policy_decision", sa.String(), nullable=True))
    op.add_column("traces", sa.Column("policy_events", sa.JSON(), nullable=True))
    op.create_foreign_key(
        "fk_trace_policy",
        "traces",
        "policies",
        ["project_id", "policy_version"],
        ["project_id", "version"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_trace_policy", "traces", type_="foreignkey")
    op.drop_column("traces", "policy_events")
    op.drop_column("traces", "policy_decision")
    op.drop_column("traces", "policy_version")
    op.drop_table("policies")
