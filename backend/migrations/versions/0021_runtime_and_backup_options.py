"""Add per-profile JVM runtime, crash auto-restart, and backup optimization columns."""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("profiles", sa.Column("jvm_min_memory_mb", sa.Integer(), nullable=True))
    op.add_column("profiles", sa.Column("jvm_max_memory_mb", sa.Integer(), nullable=True))
    op.add_column(
        "profiles",
        sa.Column("jvm_gc_preset", sa.String(24), nullable=False, server_default="default"),
    )
    op.add_column("profiles", sa.Column("java_executable", sa.Text(), nullable=True))
    op.add_column(
        "profiles",
        sa.Column("auto_restart_on_crash", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "profiles",
        sa.Column("auto_restart_max_retries", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "profiles",
        sa.Column("backup_compression", sa.String(16), nullable=False, server_default="fast"),
    )
    op.add_column(
        "profiles",
        sa.Column(
            "backup_exclude_caches", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.add_column(
        "profiles",
        sa.Column("backup_deduplicate", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("profiles", "backup_deduplicate")
    op.drop_column("profiles", "backup_exclude_caches")
    op.drop_column("profiles", "backup_compression")
    op.drop_column("profiles", "auto_restart_max_retries")
    op.drop_column("profiles", "auto_restart_on_crash")
    op.drop_column("profiles", "java_executable")
    op.drop_column("profiles", "jvm_gc_preset")
    op.drop_column("profiles", "jvm_max_memory_mb")
    op.drop_column("profiles", "jvm_min_memory_mb")
