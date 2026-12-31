"""Someone removed from a group keeps the history up to their removal.

`left_at` alone can't tell "an admin removed me" from "I left / declined / deleted it", so the
last message a removed person may read is stored on their row. Null for everyone else.

Revision ID: 0095
Revises: 0094
"""
import sqlalchemy as sa

from alembic import op

revision = "0095"
down_revision = "0094"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Fail the deploy rather than queue messaging queries behind a long transaction.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("conversation_participants",
                  sa.Column("removed_up_to_message_id", sa.Integer(), nullable=True))
    # People already removed, from the "X removed Y" line posted right after. The time check
    # leaves out anyone who was removed, added back, and then left by themselves.
    op.execute("""
        UPDATE conversation_participants p
           SET removed_up_to_message_id = r.message_id, unread_count = 0
          FROM (SELECT DISTINCT ON (m.conversation_id, t.uid)
                       m.conversation_id, t.uid::int AS user_id, m.id AS message_id, m.time
                  FROM messages m
                 CROSS JOIN LATERAL jsonb_array_elements_text(m.system_event->'target_ids') AS t(uid)
                 WHERE m.system_event->>'action' = 'removed'
                 ORDER BY m.conversation_id, t.uid, m.id DESC) r
         WHERE p.conversation_id = r.conversation_id AND p.user_id = r.user_id
           AND p.left_at IS NOT NULL AND p.accepted
           AND abs(extract(epoch FROM r.time - p.left_at)) < 60
    """)


def downgrade() -> None:
    op.drop_column("conversation_participants", "removed_up_to_message_id")
