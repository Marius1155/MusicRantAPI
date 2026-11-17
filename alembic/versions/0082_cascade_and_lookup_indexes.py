"""Indexes for lookups and cascades that had none.

Each of these is a filter the app already runs, or a foreign key Postgres has to search when
the row it points at is deleted, with no index leading on that column:

- review_likes / review_dislikes / pinned_reviews by review_id: deleting a post cascades into
  them, and their keys lead on user_id, so each delete scanned the whole table.
- messages by public_id: checked on every media-message delete (is the file still referenced?)
  and by the video finalize task.
- messages by sender_id: the account purge.
- notifications by (recipient_id, updated_at): the notification list sorts on updated_at,
  while the existing index is on created_at.
- devices by fcm_token: a push token is moved between sessions by value.

Plain indexes only, all IF NOT EXISTS, so this is safe against a database that already has
some of them and cannot fail on existing data.

Revision ID: 0082
Revises: 0081
"""
from alembic import op

revision = "0082"
down_revision = "0081"
branch_labels = None
depends_on = None

_INDEXES = (
    ("ix_review_likes_review", "review_likes (review_id)"),
    ("ix_review_dislikes_review", "review_dislikes (review_id)"),
    ("ix_pinned_reviews_review", "pinned_reviews (review_id)"),
    ("ix_messages_public_id", "messages (public_id) WHERE public_id IS NOT NULL"),
    ("ix_messages_sender", "messages (sender_id)"),
    ("ix_notifications_recipient_updated", "notifications (recipient_id, updated_at)"),
    ("ix_devices_fcm_token", "devices (fcm_token) WHERE fcm_token IS NOT NULL"),
)


def upgrade() -> None:
    for name, target in _INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")


def downgrade() -> None:
    for name, _ in _INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
