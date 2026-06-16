"""messaging: group/request state, reactions, receipts, message metadata

Fleshes out the placeholder messaging tables for real DMs + group chats: per-participant
state (role/accepted/unread/read), message reactions, delivery receipts, media dims +
idempotency + soft-delete on messages, and the inbox last_activity sort key.

Revision ID: 0042
Revises: 0041
Create Date: 2026-06-15
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

_FALSE = sa.text("false")
_TRUE = sa.text("true")


def upgrade() -> None:
    role = postgresql.ENUM("MEMBER", "ADMIN", name="participantrole")
    role.create(op.get_bind(), checkfirst=True)

    # conversations
    op.add_column("conversations", sa.Column("is_group", sa.Boolean(), nullable=False, server_default=_FALSE))
    op.add_column("conversations", sa.Column(
        "created_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
    op.add_column("conversations", sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_conversations_last_activity_at", "conversations", ["last_activity_at"])

    # conversation_participants
    op.add_column("conversation_participants", sa.Column(
        "role", postgresql.ENUM("MEMBER", "ADMIN", name="participantrole", create_type=False),
        nullable=False, server_default="MEMBER"))
    op.add_column("conversation_participants", sa.Column("accepted", sa.Boolean(), nullable=False, server_default=_TRUE))
    op.add_column("conversation_participants", sa.Column("muted", sa.Boolean(), nullable=False, server_default=_FALSE))
    op.add_column("conversation_participants", sa.Column("is_archived", sa.Boolean(), nullable=False, server_default=_FALSE))
    op.add_column("conversation_participants", sa.Column("last_read_message_id", sa.Integer(), nullable=True))
    op.add_column("conversation_participants", sa.Column("last_delivered_message_id", sa.Integer(), nullable=True))
    op.add_column("conversation_participants", sa.Column("unread_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("conversation_participants", sa.Column(
        "joined_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.add_column("conversation_participants", sa.Column("left_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_conv_participants_user_conv", "conversation_participants", ["user_id", "conversation_id"])

    # messages
    op.add_column("messages", sa.Column("public_id", sa.String(255), nullable=True))
    op.add_column("messages", sa.Column("width", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("messages", sa.Column("height", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("messages", sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("messages", sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=_FALSE))
    op.add_column("messages", sa.Column("client_msg_id", sa.String(64), nullable=True))
    op.drop_column("messages", "is_delivered")
    # preserve messages when a sender is hard-deleted (keep the thread)
    op.drop_constraint("messages_sender_id_fkey", "messages", type_="foreignkey")
    op.alter_column("messages", "sender_id", nullable=True)
    op.create_foreign_key("messages_sender_id_fkey", "messages", "users", ["sender_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_messages_conversation_id_id", "messages", ["conversation_id", "id"])
    op.create_index(
        "uq_messages_sender_client_id", "messages", ["sender_id", "client_msg_id"],
        unique=True, postgresql_where=sa.text("client_msg_id IS NOT NULL"))

    # read/delivered tracked by per-participant high-water marks instead of a per-message table
    op.drop_table("message_receipts")

    # message_reactions (one emoji per user per message)
    op.create_table(
        "message_reactions",
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("emoji", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("message_id", "user_id"),
    )

    op.drop_table("message_likes")


def downgrade() -> None:
    op.create_table(
        "message_likes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "message_id"),
    )
    op.drop_table("message_reactions")
    op.create_table(
        "message_receipts",
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("message_id", "user_id"),
    )
    op.drop_index("uq_messages_sender_client_id", table_name="messages")
    op.drop_index("ix_messages_conversation_id_id", table_name="messages")
    op.drop_constraint("messages_sender_id_fkey", "messages", type_="foreignkey")
    op.alter_column("messages", "sender_id", nullable=False)
    op.create_foreign_key("messages_sender_id_fkey", "messages", "users", ["sender_id"], ["id"], ondelete="CASCADE")
    op.add_column("messages", sa.Column("is_delivered", sa.Boolean(), nullable=False, server_default=_FALSE))
    for col in ("client_msg_id", "is_deleted", "edited_at", "height", "width", "public_id"):
        op.drop_column("messages", col)
    op.drop_index("ix_conv_participants_user_conv", table_name="conversation_participants")
    for col in ("left_at", "joined_at", "unread_count", "last_delivered_message_id",
                "last_read_message_id", "is_archived", "muted", "accepted", "role"):
        op.drop_column("conversation_participants", col)
    op.drop_index("ix_conversations_last_activity_at", table_name="conversations")
    for col in ("last_activity_at", "created_by_id", "is_group"):
        op.drop_column("conversations", col)
    postgresql.ENUM(name="participantrole").drop(op.get_bind(), checkfirst=True)
