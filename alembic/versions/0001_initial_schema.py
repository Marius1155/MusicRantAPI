"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-05-30
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Enums
    projecttype = sa.Enum("ALBUM", "EP", "MIXTAPE", "SINGLE", name="projecttype")
    projecttype.create(op.get_bind(), checkfirst=True)

    subscriptiontier = sa.Enum("FREE", "BASIC", "PRO", name="subscriptiontier")
    subscriptiontier.create(op.get_bind(), checkfirst=True)

    importtasktype = sa.Enum("DEDUPLICATION", "FEATURE_RESOLUTION", name="importtasktype")
    importtasktype.create(op.get_bind(), checkfirst=True)

    importtaskstatus = sa.Enum("PENDING_USER", "PENDING_ADMIN", "RESOLVED", name="importtaskstatus")
    importtaskstatus.create(op.get_bind(), checkfirst=True)

    # users
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("username", sa.String(50), nullable=False),
        sa.Column("hashed_password", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_verified", sa.Boolean(), nullable=False),
        sa.Column("banner_picture", sa.String(500), nullable=True),
        sa.Column("profile_picture", sa.String(500), nullable=True),
        sa.Column("bio", sa.Text(), nullable=False),
        sa.Column("pronouns", sa.String(100), nullable=False),
        sa.Column("subscription_tier", postgresql.ENUM("FREE", "BASIC", "PRO", name="subscriptiontier", create_type=False), nullable=False),
        # banner colors
        sa.Column("banner_primary_color", sa.String(7), nullable=False),
        sa.Column("banner_secondary_color", sa.String(7), nullable=False),
        sa.Column("banner_tertiary_color", sa.String(7), nullable=False),
        # profile colors
        sa.Column("profile_primary_color", sa.String(7), nullable=False),
        sa.Column("profile_secondary_color", sa.String(7), nullable=False),
        sa.Column("profile_tertiary_color", sa.String(7), nullable=False),
        # denormalized review counts (7 content types x 11 rating tiers + totals)
        sa.Column("reviews_count", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("projects_reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("songs_reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("music_videos_reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("performances_reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("covers_reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("events_reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("ranked_lists_reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
        sa.UniqueConstraint("username"),
    )
    op.create_index("ix_users_email", "users", ["email"])
    op.create_index("ix_users_username", "users", ["username"])
    op.create_index("ix_users_subscription_tier", "users", ["subscription_tier"])

    # search_history
    op.create_table(
        "search_history",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("query", sa.String(255), nullable=False),
        sa.Column("category", sa.String(50), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_search_history_user_id", "search_history", ["user_id"])

    # user_follows
    op.create_table(
        "user_follows",
        sa.Column("follower_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("followed_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("follower_id", "followed_id"),
    )

    # artists
    op.create_table(
        "artists",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("apple_music_id", sa.String(255), nullable=True),
        sa.Column("musicbrainz_id", sa.String(36), nullable=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("picture", sa.String(500), nullable=False),
        sa.Column("bio", sa.Text(), nullable=False),
        sa.Column("wikipedia", sa.String(500), nullable=True),
        sa.Column("pronouns", sa.String(100), nullable=False),
        sa.Column("birthdate", sa.String(10), nullable=True),
        sa.Column("origin", sa.String(200), nullable=False),
        sa.Column("website", sa.String(500), nullable=True),
        sa.Column("facebook", sa.String(500), nullable=True),
        sa.Column("instagram", sa.String(500), nullable=True),
        sa.Column("twitter", sa.String(500), nullable=True),
        sa.Column("youtube_channel", sa.String(500), nullable=True),
        sa.Column("spotify", sa.String(500), nullable=True),
        sa.Column("apple_music", sa.String(500), nullable=True),
        sa.Column("youtube_music", sa.String(500), nullable=True),
        sa.Column("tidal", sa.String(500), nullable=True),
        sa.Column("deezer", sa.String(500), nullable=True),
        sa.Column("soundcloud", sa.String(500), nullable=True),
        sa.Column("bandcamp", sa.String(500), nullable=True),
        sa.Column("star_average", sa.Float(), nullable=False),
        sa.Column("projects_star_average", sa.Float(), nullable=False),
        sa.Column("songs_star_average", sa.Float(), nullable=False),
        sa.Column("music_videos_star_average", sa.Float(), nullable=False),
        sa.Column("performances_star_average", sa.Float(), nullable=False),
        sa.Column("covers_star_average", sa.Float(), nullable=False),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.Column("primary_color", sa.String(7), nullable=False),
        sa.Column("secondary_color", sa.String(7), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("apple_music_id"),
        sa.UniqueConstraint("musicbrainz_id"),
    )
    op.create_index("ix_artists_name", "artists", ["name"])
    op.create_index("ix_artists_is_featured", "artists", ["is_featured"])

    # music_genres
    op.create_table(
        "music_genres",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("title"),
    )
    op.create_index("ix_music_genres_title", "music_genres", ["title"])
    op.create_index("ix_music_genres_is_featured", "music_genres", ["is_featured"])

    # artist_genres_ordered
    op.create_table(
        "artist_genres_ordered",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("artist_id", sa.Integer(), sa.ForeignKey("artists.id", ondelete="CASCADE"), nullable=False),
        sa.Column("genre_id", sa.Integer(), sa.ForeignKey("music_genres.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("artist_id", "genre_id"),
        sa.UniqueConstraint("artist_id", "position"),
    )
    op.create_index("ix_artist_genres_ordered_artist_id", "artist_genres_ordered", ["artist_id"])

    # projects
    op.create_table(
        "projects",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("apple_music_id", sa.String(255), nullable=True),
        sa.Column("musicbrainz_id", sa.String(36), nullable=True),
        sa.Column("release_group_mbid", sa.String(36), nullable=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("length", sa.Integer(), nullable=False),
        sa.Column("number_of_songs", sa.Integer(), nullable=False),
        sa.Column("release_date", sa.String(10), nullable=False),
        sa.Column("project_type", postgresql.ENUM("ALBUM", "EP", "MIXTAPE", "SINGLE", name="projecttype", create_type=False), nullable=False),
        sa.Column("record_label", sa.String(500), nullable=True),
        sa.Column("reviews_count", sa.Integer(), nullable=False),
        sa.Column("reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("star_average", sa.Float(), nullable=False),
        sa.Column("popularity_score", sa.Integer(), nullable=False),
        sa.Column("spotify", sa.String(500), nullable=True),
        sa.Column("apple_music", sa.String(500), nullable=True),
        sa.Column("youtube_music", sa.String(500), nullable=True),
        sa.Column("tidal", sa.String(500), nullable=True),
        sa.Column("deezer", sa.String(500), nullable=True),
        sa.Column("soundcloud", sa.String(500), nullable=True),
        sa.Column("bandcamp", sa.String(500), nullable=True),
        sa.Column("added_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("apple_music_id"),
        sa.UniqueConstraint("musicbrainz_id"),
    )
    op.create_index("ix_projects_title", "projects", ["title"])
    op.create_index("ix_projects_release_date", "projects", ["release_date"])
    op.create_index("ix_projects_project_type", "projects", ["project_type"])
    op.create_index("ix_projects_record_label", "projects", ["record_label"])
    op.create_index("ix_projects_popularity_score", "projects", ["popularity_score"])
    op.create_index("ix_projects_is_featured", "projects", ["is_featured"])
    op.create_index("ix_projects_release_group_mbid", "projects", ["release_group_mbid"])

    # project_alternatives
    op.create_table(
        "project_alternatives",
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("alternative_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "alternative_id"),
    )

    # project_genres_ordered
    op.create_table(
        "project_genres_ordered",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("genre_id", sa.Integer(), sa.ForeignKey("music_genres.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "genre_id"),
        sa.UniqueConstraint("project_id", "position"),
    )
    op.create_index("ix_project_genres_ordered_project_id", "project_genres_ordered", ["project_id"])

    # project_artists
    op.create_table(
        "project_artists",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("artist_id", sa.Integer(), sa.ForeignKey("artists.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "artist_id"),
        sa.UniqueConstraint("project_id", "position"),
    )
    op.create_index("ix_project_artists_project_id", "project_artists", ["project_id"])

    # songs
    op.create_table(
        "songs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("apple_music_id", sa.String(255), nullable=True),
        sa.Column("musicbrainz_id", sa.String(36), nullable=True),
        sa.Column("isrc", sa.String(12), nullable=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("length", sa.Integer(), nullable=False),
        sa.Column("preview", sa.String(500), nullable=True),
        sa.Column("release_date", sa.String(10), nullable=False),
        sa.Column("is_out", sa.Boolean(), nullable=False),
        sa.Column("reviews_count", sa.Integer(), nullable=False),
        sa.Column("reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("star_average", sa.Float(), nullable=False),
        sa.Column("popularity_score", sa.Integer(), nullable=False),
        sa.Column("spotify", sa.String(500), nullable=True),
        sa.Column("apple_music", sa.String(500), nullable=True),
        sa.Column("youtube_music", sa.String(500), nullable=True),
        sa.Column("tidal", sa.String(500), nullable=True),
        sa.Column("deezer", sa.String(500), nullable=True),
        sa.Column("soundcloud", sa.String(500), nullable=True),
        sa.Column("bandcamp", sa.String(500), nullable=True),
        sa.Column("added_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("apple_music_id"),
        sa.UniqueConstraint("musicbrainz_id"),
        sa.UniqueConstraint("isrc"),
    )
    op.create_index("ix_songs_isrc", "songs", ["isrc"])
    op.create_index("ix_songs_title", "songs", ["title"])
    op.create_index("ix_songs_release_date", "songs", ["release_date"])
    op.create_index("ix_songs_is_out", "songs", ["is_out"])
    op.create_index("ix_songs_popularity_score", "songs", ["popularity_score"])
    op.create_index("ix_songs_is_featured", "songs", ["is_featured"])

    # song_alternatives
    op.create_table(
        "song_alternatives",
        sa.Column("song_id", sa.Integer(), sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("alternative_id", sa.Integer(), sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("song_id", "alternative_id"),
    )

    # song_genres_ordered
    op.create_table(
        "song_genres_ordered",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("song_id", sa.Integer(), sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("genre_id", sa.Integer(), sa.ForeignKey("music_genres.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("song_id", "genre_id"),
        sa.UniqueConstraint("song_id", "position"),
    )
    op.create_index("ix_song_genres_ordered_song_id", "song_genres_ordered", ["song_id"])

    # song_artists
    op.create_table(
        "song_artists",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("song_id", sa.Integer(), sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("artist_id", sa.Integer(), sa.ForeignKey("artists.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("song_id", "artist_id"),
        sa.UniqueConstraint("song_id", "position"),
    )
    op.create_index("ix_song_artists_song_id", "song_artists", ["song_id"])

    # project_songs
    op.create_table(
        "project_songs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("song_id", sa.Integer(), sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("disc_number", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "song_id"),
        sa.UniqueConstraint("project_id", "disc_number", "position"),
    )
    op.create_index("ix_project_songs_project_id", "project_songs", ["project_id"])

    # unresolved_import_tasks
    op.create_table(
        "unresolved_import_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("importer_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("task_type", postgresql.ENUM("DEDUPLICATION", "FEATURE_RESOLUTION", name="importtasktype", create_type=False), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=False),
        sa.Column("resolution_payload", sa.JSON(), nullable=False),
        sa.Column("status", postgresql.ENUM("PENDING_USER", "PENDING_ADMIN", "RESOLVED", name="importtaskstatus", create_type=False), nullable=False),
        sa.Column("date_created", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("date_updated", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("partial_project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True),
        sa.Column("admin_note", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_unresolved_import_tasks_external_id", "unresolved_import_tasks", ["external_id"])
    op.create_index("ix_unresolved_import_tasks_status", "unresolved_import_tasks", ["status"])
    op.create_index("ix_unresolved_import_tasks_date_created", "unresolved_import_tasks", ["date_created"])

    # import_state
    op.create_table(
        "import_state",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("last_replication_packet", sa.Integer(), nullable=True),
        sa.Column("last_full_import_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_replication_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_replication_error", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    # Remaining tables (social, media, messaging, events)
    # (These are included for completeness so the DB matches all existing models)

    # reviews / ranked_lists / comments / reports
    op.create_table(
        "ranked_lists",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "reviews",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stars", sa.Float(), nullable=True),
        sa.Column("title", sa.String(200), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("content_type", sa.String(50), nullable=True),
        sa.Column("object_id", sa.Integer(), nullable=True),
        sa.Column("date_created", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("date_updated", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("ranked_list_id", sa.Integer(), sa.ForeignKey("ranked_lists.id", ondelete="SET NULL"), nullable=True),
        sa.Column("is_latest", sa.Boolean(), nullable=False),
        sa.Column("comments_count", sa.Integer(), nullable=False),
        sa.Column("likes_count", sa.Integer(), nullable=False),
        sa.Column("dislikes_count", sa.Integer(), nullable=False),
        sa.Column("popularity_score", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ranked_list_id"),
    )
    op.create_index("ix_reviews_user_id", "reviews", ["user_id"])
    op.create_index("ix_reviews_content_type", "reviews", ["content_type"])
    op.create_index("ix_reviews_object_id", "reviews", ["object_id"])
    op.create_index("ix_reviews_date_created", "reviews", ["date_created"])
    op.create_index("ix_reviews_is_latest", "reviews", ["is_latest"])

    op.create_table(
        "sub_reviews",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("topic", sa.String(50), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("stars", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "ranked_items",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ranked_list_id", sa.Integer(), sa.ForeignKey("ranked_lists.id", ondelete="CASCADE"), nullable=False),
        sa.Column("content_type", sa.String(50), nullable=False),
        sa.Column("object_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "comments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("replying_to_id", sa.Integer(), sa.ForeignKey("comments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("date_created", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("likes_count", sa.Integer(), nullable=False),
        sa.Column("dislikes_count", sa.Integer(), nullable=False),
        sa.Column("number_of_replies", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_comments_review_id", "comments", ["review_id"])
    op.create_index("ix_comments_user_id", "comments", ["user_id"])

    op.create_table(
        "reports",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("reporter_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("content_type", sa.String(50), nullable=False),
        sa.Column("object_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table("review_likes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "review_id"),
    )
    op.create_table("review_dislikes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("review_id", sa.Integer(), sa.ForeignKey("reviews.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "review_id"),
    )
    op.create_table("comment_likes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("comment_id", sa.Integer(), sa.ForeignKey("comments.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "comment_id"),
    )
    op.create_table("comment_dislikes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("comment_id", sa.Integer(), sa.ForeignKey("comments.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "comment_id"),
    )

    # media
    op.create_table(
        "music_videos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("youtube_id", sa.String(20), nullable=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("channel_name", sa.String(255), nullable=False),
        sa.Column("number_of_songs", sa.Integer(), nullable=False),
        sa.Column("release_date", sa.String(10), nullable=False),
        sa.Column("length", sa.Integer(), nullable=False),
        sa.Column("youtube", sa.String(500), nullable=True),
        sa.Column("thumbnail", sa.String(500), nullable=True),
        sa.Column("reviews_count", sa.Integer(), nullable=False),
        sa.Column("reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("star_average", sa.Float(), nullable=False),
        sa.Column("popularity_score", sa.Integer(), nullable=False),
        sa.Column("primary_color", sa.String(7), nullable=False),
        sa.Column("secondary_color", sa.String(7), nullable=False),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.Column("added_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table("music_video_songs",
        sa.Column("music_video_id", sa.Integer(), sa.ForeignKey("music_videos.id", ondelete="CASCADE"), nullable=False),
        sa.Column("song_id", sa.Integer(), sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("music_video_id", "song_id"),
    )

    op.create_table(
        "event_series",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("series_type", sa.String(30), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("picture", sa.String(500), nullable=True),
        sa.Column("picture_is_confirmed", sa.Boolean(), nullable=False),
        sa.Column("star_average", sa.Float(), nullable=False),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.Column("primary_color", sa.String(7), nullable=False),
        sa.Column("secondary_color", sa.String(7), nullable=False),
        sa.Column("added_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("event_type", sa.String(30), nullable=False),
        sa.Column("series_id", sa.Integer(), sa.ForeignKey("event_series.id", ondelete="SET NULL"), nullable=True),
        sa.Column("date", sa.String(10), nullable=False),
        sa.Column("location", sa.String(255), nullable=False),
        sa.Column("is_one_time", sa.Boolean(), nullable=False),
        sa.Column("reviews_count", sa.Integer(), nullable=False),
        sa.Column("reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("star_average", sa.Float(), nullable=False),
        sa.Column("popularity_score", sa.Integer(), nullable=False),
        sa.Column("primary_color", sa.String(7), nullable=False),
        sa.Column("secondary_color", sa.String(7), nullable=False),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.Column("added_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "performance_videos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("youtube_id", sa.String(20), nullable=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("channel_name", sa.String(255), nullable=False),
        sa.Column("number_of_songs", sa.Integer(), nullable=False),
        sa.Column("release_date", sa.String(10), nullable=False),
        sa.Column("length", sa.Integer(), nullable=False),
        sa.Column("youtube", sa.String(500), nullable=True),
        sa.Column("thumbnail", sa.String(500), nullable=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("events.id", ondelete="SET NULL"), nullable=True),
        sa.Column("reviews_count", sa.Integer(), nullable=False),
        sa.Column("reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("star_average", sa.Float(), nullable=False),
        sa.Column("popularity_score", sa.Integer(), nullable=False),
        sa.Column("primary_color", sa.String(7), nullable=False),
        sa.Column("secondary_color", sa.String(7), nullable=False),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.Column("added_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table("performance_video_artists",
        sa.Column("performance_video_id", sa.Integer(), sa.ForeignKey("performance_videos.id", ondelete="CASCADE"), nullable=False),
        sa.Column("artist_id", sa.Integer(), sa.ForeignKey("artists.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("performance_video_id", "artist_id"),
    )
    op.create_table("performance_video_songs",
        sa.Column("performance_video_id", sa.Integer(), sa.ForeignKey("performance_videos.id", ondelete="CASCADE"), nullable=False),
        sa.Column("song_id", sa.Integer(), sa.ForeignKey("songs.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("performance_video_id", "song_id"),
    )

    op.create_table(
        "covers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("image", sa.String(500), nullable=False),
        sa.Column("content_type", sa.String(50), nullable=False),
        sa.Column("object_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("is_confirmed", sa.Boolean(), nullable=False),
        sa.Column("reviews_count", sa.Integer(), nullable=False),
        sa.Column("reviews_count_0_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1", sa.Integer(), nullable=False),
        sa.Column("reviews_count_1_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2", sa.Integer(), nullable=False),
        sa.Column("reviews_count_2_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3", sa.Integer(), nullable=False),
        sa.Column("reviews_count_3_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4", sa.Integer(), nullable=False),
        sa.Column("reviews_count_4_5", sa.Integer(), nullable=False),
        sa.Column("reviews_count_5", sa.Integer(), nullable=False),
        sa.Column("star_average", sa.Float(), nullable=False),
        sa.Column("popularity_score", sa.Integer(), nullable=False),
        sa.Column("primary_color", sa.String(7), nullable=False),
        sa.Column("secondary_color", sa.String(7), nullable=False),
        sa.Column("is_featured", sa.Boolean(), nullable=False),
        sa.Column("featured_message", sa.Text(), nullable=False),
        sa.Column("added_by_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    # messaging
    op.create_table(
        "conversations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("picture", sa.String(500), nullable=True),
        sa.Column("latest_message_id", sa.Integer(), nullable=True),
        sa.Column("latest_message_text", sa.Text(), nullable=True),
        sa.Column("latest_message_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latest_message_sender_id", sa.Integer(), nullable=True),
        sa.Column("color", sa.String(7), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table("conversation_participants",
        sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("conversation_id", "user_id"),
    )
    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("conversation_id", sa.Integer(), sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sender_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_type", sa.String(10), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("media_url", sa.String(500), nullable=True),
        sa.Column("time", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("is_delivered", sa.Boolean(), nullable=False),
        sa.Column("replying_to_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="SET NULL"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "message_receipts",
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("message_id", "user_id"),
    )
    op.create_table("message_likes",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("message_id", sa.Integer(), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "message_id"),
    )


def downgrade() -> None:
    op.drop_table("message_likes")
    op.drop_table("message_receipts")
    op.drop_table("messages")
    op.drop_table("conversation_participants")
    op.drop_table("conversations")
    op.drop_table("covers")
    op.drop_table("performance_video_songs")
    op.drop_table("performance_video_artists")
    op.drop_table("performance_videos")
    op.drop_table("events")
    op.drop_table("event_series")
    op.drop_table("music_video_songs")
    op.drop_table("music_videos")
    op.drop_table("reports")
    op.drop_table("comment_dislikes")
    op.drop_table("comment_likes")
    op.drop_table("review_dislikes")
    op.drop_table("review_likes")
    op.drop_table("comments")
    op.drop_table("ranked_items")
    op.drop_table("sub_reviews")
    op.drop_table("reviews")
    op.drop_table("ranked_lists")
    op.drop_table("import_state")
    op.drop_table("unresolved_import_tasks")
    op.drop_table("project_songs")
    op.drop_table("song_artists")
    op.drop_table("song_genres_ordered")
    op.drop_table("song_alternatives")
    op.drop_table("songs")
    op.drop_table("project_artists")
    op.drop_table("project_genres_ordered")
    op.drop_table("project_alternatives")
    op.drop_table("projects")
    op.drop_table("artist_genres_ordered")
    op.drop_table("music_genres")
    op.drop_table("artists")
    op.drop_table("user_follows")
    op.drop_table("search_history")
    op.drop_table("users")
    sa.Enum(name="importtaskstatus").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="importtasktype").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="subscriptiontier").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="projecttype").drop(op.get_bind(), checkfirst=True)
