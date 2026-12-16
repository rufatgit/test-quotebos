"""Add author image metadata and user role.

Revision ID: a6c4e91f2b73
Revises: 817b22eb2329
Create Date: 2026-12-11

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a6c4e91f2b73"
down_revision: Union[str, Sequence[str], None] = "817b22eb2329"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("Author", sa.Column("image_credit", sa.String(), nullable=True))
    op.add_column("Author", sa.Column("image_license", sa.String(), nullable=True))
    op.add_column("Author", sa.Column("image_source_url", sa.String(), nullable=True))
    op.add_column(
        "User",
        sa.Column("role", sa.String(), server_default="user", nullable=False),
    )


def downgrade() -> None:
    # This downgrade discards values stored in these columns, including assigned roles.
    op.drop_column("User", "role")
    op.drop_column("Author", "image_source_url")
    op.drop_column("Author", "image_license")
    op.drop_column("Author", "image_credit")
