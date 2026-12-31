import enum
from datetime import datetime

from sqlalchemy import (
    Boolean, DateTime, Enum as SQLEnum, ForeignKey, Index, Integer, String, Text, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.mixins import AdaptiveColorsMixin


class MessageType(str, enum.Enum):
    TEXT = "TEXT"
    IMAGE = "IMAGE"
    VIDEO = "VIDEO"
    GIF = "GIF"
    SHARE = "SHARE"  # a shared post/review, user, or catalog object (polymorphic ref)
    SYSTEM = "SYSTEM"  # a group event line ("Ana added Bob"); the event is in system_event
    AUDIO = "AUDIO"  # a voice message (AAC in an MP4 container), length in duration_ms


class ParticipantRole(str, enum.Enum):
    MEMBER = "MEMBER"
    ADMIN = "ADMIN"  # can add/remove members, rename, set picture, promote (groups only)


class Conversation(AdaptiveColorsMixin, Base):
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    is_group: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    # Group chat fields - null for a DM, set for a named group. The picture drives the 12
    # adaptive colors (AdaptiveColorsMixin), same as covers/events.
    name: Mapped[str | None] = mapped_column(String(255))
    picture: Mapped[str | None] = mapped_column(String(500))

    # Chat theme, shared by everyone in the conversation (DM or group): a background image and
    # the 12 colors (COLOR_FIELDS) the chat uses instead of the picture's. Colors come from the
    # image unless someone picked their own; either can be set without the other.
    theme_background: Mapped[str | None] = mapped_column(String(500))
    theme_colors: Mapped[dict | None] = mapped_column(JSONB)

    # Denormalized for fast inbox rendering. latest_message_* tracks the actual last message;
    # last_activity_at also moves on reactions, and is what the inbox is sorted by.
    latest_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL", use_alter=True)
    )
    latest_message_text: Mapped[str] = mapped_column(Text, default="")
    latest_message_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latest_message_sender_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class ConversationParticipant(Base):
    """A user's membership in a conversation, with their per-conversation state."""

    __tablename__ = "conversation_participants"
    __table_args__ = (
        Index("ix_conv_participants_user_conv", "user_id", "conversation_id"),
    )

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[ParticipantRole] = mapped_column(
        SQLEnum(ParticipantRole, name="participantrole"), default=ParticipantRole.MEMBER
    )
    # false = a pending message request (recipient hasn't accepted yet)
    accepted: Mapped[bool] = mapped_column(Boolean, default=True)
    muted: Mapped[bool] = mapped_column(Boolean, default=False)
    # null with muted = muted until turned back on
    muted_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    # receipt high-water marks: read/delivered up to this message id (cheap group receipts)
    last_read_message_id: Mapped[int | None] = mapped_column(Integer, default=None)
    last_delivered_message_id: Mapped[int | None] = mapped_column(Integer, default=None)
    unread_count: Mapped[int] = mapped_column(Integer, default=0)
    # delete-for-you: messages up to this id are hidden from this user (0 = an empty chat)
    cleared_up_to_message_id: Mapped[int | None] = mapped_column(Integer, default=None)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # set with left_at when an admin removed them (not when they left): the group stays in
    # their inbox, readable up to this message id
    removed_up_to_message_id: Mapped[int | None] = mapped_column(Integer, default=None)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_id_id", "conversation_id", "id"),
        # idempotency: dedup a sender's retried send
        Index(
            "uq_messages_sender_client_id", "sender_id", "client_msg_id", unique=True,
            postgresql_where=text("client_msg_id IS NOT NULL"),
        ),
        # "is this stored file still referenced?" on delete, and the video finalize lookup
        Index("ix_messages_public_id", "public_id", postgresql_where=text("public_id IS NOT NULL")),
        Index("ix_messages_sender", "sender_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    sender_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    message_type: Mapped[MessageType] = mapped_column(
        SQLEnum(MessageType, name="messagetype"), default=MessageType.TEXT
    )
    text: Mapped[str | None] = mapped_column(Text)
    # SHARE messages: a polymorphic reference to the shared post/review, user, or catalog
    # object (null for every other message type). The text field carries an optional caption.
    shared_content_type: Mapped[str | None] = mapped_column(String(50))
    shared_object_id: Mapped[int | None] = mapped_column(Integer)
    media_url: Mapped[str | None] = mapped_column(String(500))
    # Storage key prefix for an image/video message (null for text/gif), so the asset can
    # be destroyed when the message is deleted / the sender is purged.
    public_id: Mapped[str | None] = mapped_column(String(255))
    # Video (set after transcode), or a KLIPY clip's animated preview.
    poster_url: Mapped[str | None] = mapped_column(String(500))
    # GIF messages from KLIPY: "klipy:<gif|sticker|clip|meme>:<slug>". Null for GIPHY, whose
    # URLs contain the id.
    gif_id: Mapped[str | None] = mapped_column(String(255))
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer)  # voice messages only
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)  # unsend / report takedown
    replying_to_id: Mapped[int | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"))
    # client-generated id for idempotent at-least-once sends + optimistic UI
    client_msg_id: Mapped[str | None] = mapped_column(String(64))
    # Sent on from another conversation (shown as "Forwarded").
    forwarded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # SYSTEM messages only: {"action", "actor_id", "actor_name", "target_ids", "target_names", "name"?}.
    # Names are captured when it happened, so the line reads the same later.
    system_event: Mapped[dict | None] = mapped_column(JSONB)
    # Camera photo/video that each recipient may open this many times (1 or 2); null = kept in
    # the chat as usual. Its URL is never serialized: it's handed out per view by POST /view.
    view_limit: Mapped[int | None] = mapped_column(Integer)


class MessageView(Base):
    """How many times a recipient has opened a view-limited message."""

    __tablename__ = "message_views"

    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    views: Mapped[int] = mapped_column(Integer, default=0)
    last_viewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MessageReaction(Base):
    """One emoji reaction per (user, message); re-reacting replaces the emoji."""

    __tablename__ = "message_reactions"

    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    emoji: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
