"""Count automatic re-downloads when the analysis service no longer has a video.

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "works", sa.Column("auto_redownloads", sa.Integer, nullable=False, server_default="0")
    )


def downgrade() -> None:
    op.drop_column("works", "auto_redownloads")
