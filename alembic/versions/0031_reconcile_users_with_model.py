"""reconcile users table with the User model

The User model's denormalized review-count columns were renamed (plural entity prefix ->
singular: covers_->cover_, etc.), the ranked_lists count was dropped, the overall and
per-type half-star buckets were added, and the old top-level color fields
(banner_/profile_{primary,secondary,tertiary}_color) were replaced by custom_primary_color
/ custom_secondary_color. No migration ever applied these, so a migration-built schema (and
the live RDS DB) didn't match the model. users is empty pre-launch, so this is a pure
drop/add - no data migration. Idempotent (IF [NOT] EXISTS) so it's safe whatever shape the
target started in.

Revision ID: 0031
Revises: 0030
Create Date: 2026-06-14
"""

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

_BUCKETS = ["0_5", "1", "1_5", "2", "2_5", "3", "3_5", "4", "4_5", "5"]

# per-type count families in the model (singular); the overall "reviews_count" base already
# exists, so for it we only add the buckets.
_MODEL_COUNT_PREFIXES = [
    "cover_reviews_count", "event_reviews_count", "song_reviews_count",
    "project_reviews_count", "music_video_reviews_count", "performance_video_reviews_count",
]
_MODEL_COLORS = ["custom_primary_color", "custom_secondary_color"]

# stale families the migrations created (plural + ranked_lists) and old color fields.
_OLD_COUNT_PREFIXES = [
    "covers_reviews_count", "events_reviews_count", "songs_reviews_count",
    "projects_reviews_count", "music_videos_reviews_count", "performances_reviews_count",
    "ranked_lists_reviews_count",
]
_OLD_COLORS = [
    "banner_primary_color", "banner_secondary_color", "banner_tertiary_color",
    "profile_primary_color", "profile_secondary_color", "profile_tertiary_color",
]


def _count_columns(prefixes, with_base=True):
    cols = []
    for p in prefixes:
        if with_base:
            cols.append(p)
        cols += [f"{p}_{b}" for b in _BUCKETS]
    return cols


def _alter(actions):
    op.execute("ALTER TABLE users " + ", ".join(actions))


def _add_counts(cols):
    return [f"ADD COLUMN IF NOT EXISTS {c} INTEGER NOT NULL DEFAULT 0" for c in cols]


def _add_colors(cols):
    return [f"ADD COLUMN IF NOT EXISTS {c} VARCHAR(7) NOT NULL DEFAULT ''" for c in cols]


def upgrade() -> None:
    add = (
        _add_counts(_count_columns(["reviews_count"], with_base=False))
        + _add_counts(_count_columns(_MODEL_COUNT_PREFIXES))
        + _add_colors(_MODEL_COLORS)
    )
    _alter(add)

    drop_cols = _count_columns(_OLD_COUNT_PREFIXES) + _OLD_COLORS
    _alter([f"DROP COLUMN IF EXISTS {c}" for c in drop_cols])


def downgrade() -> None:
    # recreate the old shape, drop the model columns
    _alter(_add_counts(_count_columns(_OLD_COUNT_PREFIXES)) + _add_colors(_OLD_COLORS))

    drop_cols = (
        _count_columns(["reviews_count"], with_base=False)
        + _count_columns(_MODEL_COUNT_PREFIXES)
        + _MODEL_COLORS
    )
    _alter([f"DROP COLUMN IF EXISTS {c}" for c in drop_cols])
