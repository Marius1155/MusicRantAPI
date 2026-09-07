"""Reconcile the schema with the models: one renamed column and 18 missing indexes.

`reports.reporter_id` is the live one: the model and every caller use `Report.user_id`, so
POST /reports has been failing with "column reports.user_id does not exist" - which is why the
table has zero rows. Renaming the column fixes reporting.

The indexes are drift, not new design: every one is an `index=True` in app/models that no
migration ever created (mostly on the media/event tables, built before the catalog contribution
flows existed). Every table involved is small today - covers is the largest at 857 rows - so this
is instant, and it stops being instant once people start filling them.

Revision ID: 0060
Revises: 0059
"""
from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None

_INDEXES = [
    ("ix_covers_is_featured", "covers", ['is_featured']),
    ("ix_covers_popularity_score", "covers", ['popularity_score']),
    ("ix_event_series_is_featured", "event_series", ['is_featured']),
    ("ix_event_series_series_type", "event_series", ['series_type']),
    ("ix_events_event_type", "events", ['event_type']),
    ("ix_events_is_featured", "events", ['is_featured']),
    ("ix_events_popularity_score", "events", ['popularity_score']),
    ("ix_music_videos_is_featured", "music_videos", ['is_featured']),
    ("ix_music_videos_popularity_score", "music_videos", ['popularity_score']),
    ("ix_music_videos_release_date", "music_videos", ['release_date']),
    ("ix_music_videos_title", "music_videos", ['title']),
    ("ix_performance_videos_is_featured", "performance_videos", ['is_featured']),
    ("ix_performance_videos_popularity_score", "performance_videos", ['popularity_score']),
    ("ix_performance_videos_release_date", "performance_videos", ['release_date']),
    ("ix_performance_videos_title", "performance_videos", ['title']),
    ("ix_ranked_items_ranked_list_id", "ranked_items", ['ranked_list_id']),
    ("ix_reports_user_id", "reports", ['user_id']),
    ("ix_search_history_category", "search_history", ['category']),
]


def upgrade() -> None:
    op.alter_column("reports", "reporter_id", new_column_name="user_id")
    for name, table, columns in _INDEXES:
        op.create_index(name, table, columns, if_not_exists=True)


def downgrade() -> None:
    for name, table, _ in _INDEXES:
        op.drop_index(name, table_name=table, if_exists=True)
    op.alter_column("reports", "user_id", new_column_name="reporter_id")
