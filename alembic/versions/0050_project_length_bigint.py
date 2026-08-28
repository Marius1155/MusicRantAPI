"""widen projects.length to bigint

projects.length is the sum of its tracks' lengths, and that sum can exceed int32 even when
no individual track does: one release group summed to 2,147,678,148 ms across 17 tracks
(one of them 241,693,240 ms — 2.8 days, plainly wrong in MusicBrainz, but we store what the
source says rather than second-guess it). The overflow aborted the derivation transaction,
and since projects are written last that stranded the already-committed songs on no album.

Scope is deliberately projects only. Measured against the mirror: max recording.length and
track.length are both 2,096,661,000, so no song row is at risk — and songs is 27M rows,
where int -> bigint means a full table rewrite. Worth revisiting if a track ever crosses
int32 (the current max sits at ~97.6% of it).

Unlike varchar -> text, int -> bigint is NOT binary coercible: this rewrites the table and
holds an ACCESS EXCLUSIVE lock. 3.5M rows, so short, but do not run it during a derivation.

Revision ID: 0050
Revises: 0049
Create Date: 2026-08-25
"""
from alembic import op
import sqlalchemy as sa

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("projects", "length", type_=sa.BigInteger(),
                    existing_type=sa.Integer(), existing_nullable=False)


def downgrade() -> None:
    op.execute("UPDATE projects SET length = 0 WHERE length > 2147483647")
    op.alter_column("projects", "length", type_=sa.Integer(),
                    existing_type=sa.BigInteger(), existing_nullable=False)
