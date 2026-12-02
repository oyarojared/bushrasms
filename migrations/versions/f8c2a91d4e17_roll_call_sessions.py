"""School-defined roll call sessions, statuses, and registers.

Revision ID: f8c2a91d4e17
Revises: a91c0e4b7d33
Create Date: 2026-11-29 05:20:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "f8c2a91d4e17"
down_revision = "a91c0e4b7d33"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "roll_call_setup",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("branch_id"),
    )
    op.create_table(
        "roll_call_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("weekdays", sa.JSON(), nullable=False),
        sa.Column("grade_forms", sa.JSON(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_roll_call_sessions_branch_id",
        "roll_call_sessions",
        ["branch_id"],
    )
    op.create_table(
        "roll_call_statuses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=24), nullable=False),
        sa.Column("code", sa.String(length=3), nullable=False),
        sa.Column("counts_as_present", sa.Boolean(), nullable=False),
        sa.Column("requires_note", sa.Boolean(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_roll_call_statuses_branch_id",
        "roll_call_statuses",
        ["branch_id"],
    )
    op.create_table(
        "roll_call_registers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=False),
        sa.Column("class_id", sa.Integer(), nullable=False),
        sa.Column("stream", sa.String(length=50), nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("session_name", sa.String(length=40), nullable=False),
        sa.Column("class_name", sa.String(length=80), nullable=False),
        sa.Column("register_date", sa.Date(), nullable=False),
        sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("marked_by_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["class_id"], ["branch_classes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["marked_by_id"], ["teachers.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["roll_call_sessions.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "branch_id",
            "class_id",
            "stream",
            "session_id",
            "register_date",
            name="uq_roll_call_register",
        ),
    )
    op.create_index(
        "ix_roll_call_registers_branch_id",
        "roll_call_registers",
        ["branch_id"],
    )
    op.create_index(
        "ix_roll_call_registers_register_date",
        "roll_call_registers",
        ["register_date"],
    )
    op.create_table(
        "roll_call_marks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("register_id", sa.Integer(), nullable=False),
        sa.Column("student_id", sa.Integer(), nullable=False),
        sa.Column("status_id", sa.Integer(), nullable=True),
        sa.Column("status_name", sa.String(length=24), nullable=False),
        sa.Column("counts_as_present", sa.Boolean(), nullable=False),
        sa.Column("note", sa.String(length=200), nullable=True),
        sa.Column("marked_by_id", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["marked_by_id"], ["teachers.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["register_id"], ["roll_call_registers.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["status_id"], ["roll_call_statuses.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["student_id"], ["students.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "register_id",
            "student_id",
            name="uq_roll_call_mark_student",
        ),
    )
    op.create_index(
        "ix_roll_call_marks_register_id",
        "roll_call_marks",
        ["register_id"],
    )


def downgrade():
    op.drop_index("ix_roll_call_marks_register_id", table_name="roll_call_marks")
    op.drop_table("roll_call_marks")
    op.drop_index("ix_roll_call_registers_register_date", table_name="roll_call_registers")
    op.drop_index("ix_roll_call_registers_branch_id", table_name="roll_call_registers")
    op.drop_table("roll_call_registers")
    op.drop_index("ix_roll_call_statuses_branch_id", table_name="roll_call_statuses")
    op.drop_table("roll_call_statuses")
    op.drop_index("ix_roll_call_sessions_branch_id", table_name="roll_call_sessions")
    op.drop_table("roll_call_sessions")
    op.drop_table("roll_call_setup")
