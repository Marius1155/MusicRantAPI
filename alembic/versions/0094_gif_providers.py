"""GIFs from a second provider (KLIPY): their id on messages, post media and saved GIFs.

KLIPY's file URLs don't contain the item's id, so it is stored next to the URL. It also says
what the item is: "klipy:sticker:<slug>", "klipy:clip:<slug>"...

Revision ID: 0094
Revises: 0093
"""
import sqlalchemy as sa

from alembic import op

revision = "0094"
down_revision = "0093"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Fail the deploy rather than queue messaging queries behind a long transaction.
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Nullable columns and a longer varchar: catalog-only changes, no table rewrite.
    op.add_column("messages", sa.Column("gif_id", sa.String(255), nullable=True))
    op.add_column("review_media", sa.Column("gif_id", sa.String(255), nullable=True))
    op.add_column("saved_gifs", sa.Column("preview_url", sa.String(500), nullable=True))
    op.alter_column("saved_gifs", "giphy_id", type_=sa.String(255), existing_type=sa.String(64),
                    existing_nullable=False)


def downgrade() -> None:
    op.execute("DELETE FROM saved_gifs WHERE length(giphy_id) > 64")
    op.alter_column("saved_gifs", "giphy_id", type_=sa.String(64), existing_type=sa.String(255),
                    existing_nullable=False)
    op.drop_column("saved_gifs", "preview_url")
    op.drop_column("review_media", "gif_id")
    op.drop_column("messages", "gif_id")
