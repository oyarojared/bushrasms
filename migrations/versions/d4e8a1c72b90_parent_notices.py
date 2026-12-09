"""Parent portal notices sent by school admins.

Revision ID: d4e8a1c72b90
Revises: c8e1a4b72f90
Create Date: 2026-12-08 20:10:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "d4e8a1c72b90"
down_revision = "c8e1a4b72f90"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "parent_notices",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sender_id", sa.Integer(), nullable=False),
        sa.Column("branch_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("audience_label", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sender_id"], ["teachers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_parent_notices_sender_id", "parent_notices", ["sender_id"])
    op.create_index("ix_parent_notices_branch_id", "parent_notices", ["branch_id"])

    op.create_table(
        "parent_notice_recipients",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("notice_id", sa.Integer(), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=False),
        sa.Column("opened_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["notice_id"], ["parent_notices.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["parent_id"], ["parents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "notice_id", "parent_id", name="uq_parent_notice_recipient"
        ),
    )
    op.create_index(
        "ix_parent_notice_recipients_notice_id",
        "parent_notice_recipients",
        ["notice_id"],
    )
    op.create_index(
        "ix_parent_notice_recipients_parent_id",
        "parent_notice_recipients",
        ["parent_id"],
    )


def downgrade():
    op.drop_index(
        "ix_parent_notice_recipients_parent_id",
        table_name="parent_notice_recipients",
    )
    op.drop_index(
        "ix_parent_notice_recipients_notice_id",
        table_name="parent_notice_recipients",
    )
    op.drop_table("parent_notice_recipients")
    op.drop_index("ix_parent_notices_branch_id", table_name="parent_notices")
    op.drop_index("ix_parent_notices_sender_id", table_name="parent_notices")
    op.drop_table("parent_notices")
