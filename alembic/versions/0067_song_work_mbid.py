"""Add songs.work_mbid - the MusicBrainz work a recording is *of*.

Search deduplicates near-identical catalog rows so one song does not fill the page with its
own re-releases. The key was title + primary artist, which cannot distinguish two cases that
look identical on every field we store:

  - Madonna has **twelve** recordings of "Vogue" (studio, three tours, radio edits). One
    should be shown.
  - Madonna has **two different songs** called "Forbidden Love" - the 1994 Bedtime Stories
    ballad and the 2005 Confessions on a Dance Floor track. Both should be shown.

Both groups carry different ISRCs, different lengths and different albums, so neither could
break the tie; searching "Forbidden Love Madonna" returned only the 1994 one and the 2005
song was unreachable from search. The MusicBrainz *work* is the thing that separates them:
the Vogues are all recordings of one work, the Forbidden Loves are two works.

Nullable and unindexed on purpose. It is only ever read while building a search document
for rows already selected by id, so an index would be 30M rows of write cost for a lookup
nothing performs. Adding a nullable column with no default is a metadata-only change in
Postgres 11+, so this does not rewrite the table.

Null means "no single work": either MusicBrainz has no work link for the recording, or it
links to several (a medley), where no one work identifies the song. Both fall back to the
old title + artist key, which over-collapses but never splits one song into many.

Backfilled from the mirror by scripts/backfill_song_works.py; the search index must then be
rebuilt for songs, because dedup_key is baked into each document.

Revision ID: 0067
Revises: 0066
"""
import sqlalchemy as sa
from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("songs", sa.Column("work_mbid", sa.String(length=36), nullable=True))


def downgrade() -> None:
    op.drop_column("songs", "work_mbid")
