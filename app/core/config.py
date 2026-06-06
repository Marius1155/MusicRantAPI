from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings from .env (secrets live only in .env)."""
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # required; no default so a missing/broken .env fails loudly
    DATABASE_URL: str
    MIRROR_DATABASE_URL: str            # MusicBrainz mirror (read-only for us)
    # Schema the mirror's tables live in (mbdata/mbslave default is "musicbrainz").
    MIRROR_DB_SCHEMA: str = ""
    REDIS_URL: str = ""
    SECRET_KEY: str = ""
    DEBUG: bool = False

    # AWS
    AWS_REGION: str = ""
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    S3_IMPORT_BUCKET: str = ""

    # SQS queue URLs (full https://sqs… URLs)
    SQS_HIGH_PRIORITY_URL: str = ""
    SQS_NORMAL_URL: str = ""
    SQS_IMPORT_URL: str = ""
    # Lazy on-access enrichment queue: Apple Music lookups + Cloudinary cover uploads.
    SQS_ENRICHMENT_URL: str = ""

    # Apple Music API (lazy enrichment: previews + canonical links)
    APPLE_MUSIC_KEY_ID: str = ""
    APPLE_MUSIC_TEAM_ID: str = ""
    APPLE_MUSIC_PRIVATE_KEY: str = ""           # the .p8 PEM contents (from Secrets Manager)
    APPLE_MUSIC_STOREFRONTS: str = "ca,us,gb"   # tried in order; CA first (uncensored titles)
    APPLE_MUSIC_RATE_PER_SEC: float = 5.0       # global polite request rate (token bucket)
    APPLE_MUSIC_TOKEN_TTL_DAYS: int = 150       # developer-token lifetime (Apple max ~180d)
    APPLE_ENRICH_TTL_DAYS: int = 30             # re-check gate (skip if checked within this window)

    # MusicBrainz
    MB_DUMP_S3_PREFIX: str = "mbdump/"
    MB_REPLICATION_BASE_URL: str = "https://data.metabrainz.org/pub/musicbrainz/data/replication"

    # Cloudinary
    CLOUDINARY_CLOUD_NAME: str = ""
    CLOUDINARY_API_KEY: str = ""
    CLOUDINARY_API_SECRET: str = ""
    CAA_FRONT_SIZE: int = 1200          # Cover Art Archive rendition (250/500/1200); stays under Cloudinary's 10MB free upload cap
    COVER_ENRICH_TTL_DAYS: int = 30     # re-check gate for lazy cover uploads (skip if checked within this window)

    # Celery / import tuning
    IMPORT_BATCH_SIZE: int = 100


settings = Settings()
