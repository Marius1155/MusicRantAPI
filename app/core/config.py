import json
import os

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import model_validator

# ECS injects the whole `musicrant/app` secret as this one variable (audit D14), so the deploy
# never needs to read the secret to list its keys. Unpacked into ordinary environment
# variables before Settings loads; a variable set on its own wins over the same key in here.
APP_SECRET_ENV = "MUSICRANT_APP_SECRET"
# Credentials come from the task IAM role, never from static keys in the secret.
_NEVER_FROM_SECRET = {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}


def _unpack_app_secret() -> None:
    raw = os.environ.pop(APP_SECRET_ENV, None)
    if not raw:
        return
    try:
        values = json.loads(raw)
    except ValueError as exc:
        # Fail the start: ECS then keeps the previous task running.
        raise RuntimeError(f"{APP_SECRET_ENV} is not valid JSON") from exc
    if not isinstance(values, dict):
        raise RuntimeError(f"{APP_SECRET_ENV} must be a JSON object")
    for key, value in values.items():
        if key in _NEVER_FROM_SECRET or key in os.environ:
            continue
        os.environ[key] = value if isinstance(value, str) else json.dumps(value)


_unpack_app_secret()

# Placeholder secret shipped in the sample .env; must never reach a real deployment.
_PLACEHOLDER_SECRET = "changeme-replace-with-256-bit-random-secret"


class Settings(BaseSettings):
    """Settings from .env (secrets live only in .env)."""
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # DANGEROUS in prod: lets any authenticated user set their own subscription tier via
    # POST /users/me/dev-tier. Must stay False everywhere except local testing.
    ALLOW_SELF_TIER_SWITCH: bool = False
    DATABASE_URL: str
    MIRROR_DATABASE_URL: str            # MusicBrainz mirror (read-only for us)
    # Schema the mirror's tables live in (mbdata/mbslave default is "musicbrainz").
    MIRROR_DB_SCHEMA: str = ""
    REDIS_URL: str = ""
    SECRET_KEY: str = ""
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"

    # AWS
    AWS_REGION: str = ""
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    S3_IMPORT_BUCKET: str = ""

    # Media on S3 + CloudFront (see MEDIA_S3_PLAN.md)
    S3_UPLOADS_BUCKET: str = ""            # quarantine: client-writable, 24h lifecycle, never served
    S3_MEDIA_BUCKET: str = ""              # server-write-only, the CloudFront origin
    MEDIA_CDN_DOMAIN: str = ""             # e.g. media.musicrant.app; blank = media is unconfigured
    MEDIA_UPLOAD_URL_TTL_SEC: int = 900    # presigned PUT validity
    # Headroom for a modern phone photo; we re-encode anyway and the quarantine
    # bucket empties itself daily, so a generous cap costs nothing.
    MEDIA_MAX_UPLOAD_BYTES: int = 40 * 1024 * 1024
    MEDIA_MAX_VIDEO_BYTES: int = 200 * 1024 * 1024
    # A 5-minute voice message is ~2.5MB at the app's 64kbps AAC; the cap leaves room.
    MEDIA_MAX_AUDIO_BYTES: int = 20 * 1024 * 1024
    VOICE_MESSAGE_MAX_SECONDS: int = 300
    # Rekognition moderation: "" = off. Labels at or above the confidence threshold reject.
    MEDIA_MODERATION: str = ""             # e.g. "rekognition"
    # 90, not Rekognition's suggested 80: a featureless skin-tone image scored 84.8% for
    # "Explicit Nudity" in testing, while real photos and album art scored 0. Genuine explicit
    # content scores far higher, so the headroom costs little.
    MEDIA_MODERATION_MIN_CONFIDENCE: float = 90.0
    # Sent by CloudFront on the regenerate-on-miss request, so /internal/media can tell a real
    # CDN miss from someone calling the endpoint directly. Blank = the route stays disabled.
    MEDIA_FALLBACK_SECRET: str = ""
    # CloudFront signed cookies for DM media. Blank = DM media is served unsigned.
    MEDIA_SIGNING_KEY_ID: str = ""
    MEDIA_SIGNING_PRIVATE_KEY: str = ""
    MEDIA_SIGNING_TTL_SEC: int = 86400     # a day; the client re-mints on launch
    # MediaConvert transcodes posted video; blank = video posting stays on the old path.
    MEDIACONVERT_ROLE_ARN: str = ""
    MEDIACONVERT_ENDPOINT: str = ""          # account-specific; looked up once when blank

    # SQS queue URLs (full https://sqs… URLs)
    SQS_HIGH_PRIORITY_URL: str = ""
    SQS_NORMAL_URL: str = ""
    SQS_IMPORT_URL: str = ""
    # Lazy on-access enrichment queue: Apple Music lookups + cover uploads.
    SQS_ENRICHMENT_URL: str = ""
    # Serverless switches (infra/README.md). Both off = everything on Celery, as today.
    # ENRICHMENT_VIA_LAMBDA: enrichment producers send raw JSON to the SQS queue for the
    #   enrichment Lambda instead of Celery messages (needs NAT + RDS Proxy, M1-M3).
    # CRONS_VIA_EVENTBRIDGE: Beat schedules nothing; EventBridge Scheduler invokes the
    #   scheduler Lambda, which enqueues the same Beat jobs for the workers (needs no VPC).
    ENRICHMENT_VIA_LAMBDA: bool = False
    CRONS_VIA_EVENTBRIDGE: bool = False

    # Apple Music API (lazy enrichment: previews + canonical links)
    APPLE_MUSIC_KEY_ID: str = ""
    APPLE_MUSIC_TEAM_ID: str = ""
    APPLE_MUSIC_PRIVATE_KEY: str = ""           # the .p8 PEM contents (from Secrets Manager)
    APPLE_MUSIC_STOREFRONTS: str = "ca,us,gb"   # tried in order; CA first (uncensored titles)
    APPLE_MUSIC_RATE_PER_SEC: float = 5.0       # global polite request rate (token bucket)
    APPLE_MUSIC_TOKEN_TTL_DAYS: int = 150       # developer-token lifetime (Apple max ~180d)
    APPLE_ENRICH_TTL_DAYS: int = 30             # re-check gate (skip if checked within this window)
    # Artist photos (lazy, from Apple Music, re-hosted on S3). Apple artist art is
    # square+framed, so we fetch a high-quality master and serve it downscaled.
    ARTIST_PHOTO_SIZE: int = 1000               # square master we request from Apple's artwork template
    ARTIST_PHOTO_MISS_TTL_DAYS: int = 30        # retry gate when an artist has no photo yet
    ARTIST_PHOTO_HIT_TTL_DAYS: int = 90         # refresh gate once a photo exists (artists rarely change it)

    # MusicBrainz
    MB_DUMP_S3_PREFIX: str = "mbdump/"
    MB_REPLICATION_BASE_URL: str = "https://data.metabrainz.org/pub/musicbrainz/data/replication"

    CAA_FRONT_SIZE: int = 1200          # Cover Art Archive rendition (250/500/1200)
    COVER_ENRICH_TTL_DAYS: int = 30     # re-check gate for lazy cover uploads (skip if checked within this window)

    # Celery / import tuning
    IMPORT_BATCH_SIZE: int = 100

    # transactional email (provider in app/integrations/email.py)
    EMAIL_PROVIDER: str = "resend"              # "resend" | "sendgrid" | "ses" | "console"
    EMAIL_FROM: str = "MusicRANT <noreply@musicrant.app>"
    RESEND_API_KEY: str = ""
    SENDGRID_API_KEY: str = ""                  # only if EMAIL_PROVIDER="sendgrid"

    # signup verification codes (stored in Valkey, never Postgres)
    EMAIL_CODE_TTL_MIN: int = 10               # how long a code is valid (Valkey TTL on every code)
    EMAIL_CODE_MAX_ATTEMPTS: int = 5           # wrong tries before the code is burned
    EMAIL_CODE_RESEND_COOLDOWN_SEC: int = 60   # min gap between resend requests
    EMAIL_CODE_MAX_PER_DAY: int = 10           # codes one address can be sent in 24h
    EMAIL_HOURLY_ALERT_THRESHOLD: int = 500    # log loudly past this many sends in an hour
    EMAIL_BOUNCE_SUPPRESS_DAYS: int = 30       # how long a hard-bounced address stays suppressed
    RESEND_WEBHOOK_SECRET: str = ""            # Svix signing secret for /webhooks/resend ("" = off)
    # Throwaway providers, blocked at signup. Not exhaustive by design: this trims casual
    # abuse, it is not the defence against a scripted flood (that needs a signup challenge).
    DISPOSABLE_EMAIL_DOMAINS: str = (
        "mailinator.com,guerrillamail.com,guerrillamail.net,guerrillamail.org,sharklasers.com,"
        "10minutemail.com,10minutemail.net,tempmail.com,temp-mail.org,throwawaymail.com,"
        "yopmail.com,yopmail.net,trashmail.com,getnada.com,dispostable.com,maildrop.cc,"
        "fakeinbox.com,mintemail.com,mohmal.com,emailondeck.com,spamgourmet.com,mailnesia.com,"
        "tempr.email,discard.email,tempmailo.com,moakt.com,inboxkitten.com"
    )

    # Social sign-in (verified server-side against each provider's JWKS)
    # Comma-separated so one backend accepts iOS + Android + Web client IDs.
    GOOGLE_CLIENT_IDS: str = ""                 # OAuth client IDs (…apps.googleusercontent.com)
    APPLE_CLIENT_IDS: str = ""                  # app bundle ID(s) + Service ID for web
    # Refuse Google/Apple sign-ins without a one-time nonce (D11). Off until old app builds are gone.
    SOCIAL_NONCE_REQUIRED: bool = False
    # Sign in with Apple key (a .p8 from the Apple developer portal with "Sign in with Apple"
    # enabled), for exchanging the app's authorization code and revoking the user's Apple
    # tokens when they delete their account (Apple requires it). Team id falls back to
    # APPLE_MUSIC_TEAM_ID (same developer account). Blank = no exchange, no revocation.
    APPLE_SIGNIN_KEY_ID: str = ""
    APPLE_SIGNIN_PRIVATE_KEY: str = ""
    APPLE_TEAM_ID: str = ""

    # Signup captcha (hCaptcha). Unset = disabled, so dev/tests need no network.
    # Guards the one endpoint rate limits can't: a signup flood rotates both the email and
    # the IP, so no throttle can key on anything - see app/integrations/hcaptcha.py.
    HCAPTCHA_SECRET: str = ""
    HCAPTCHA_SITE_KEY: str = ""        # also sent to siteverify to bind the solve to us

    # Account lifecycle / profile
    ACCOUNT_DELETION_GRACE_DAYS: int = 30      # soft-deleted accounts are purged after this
    # An unverified signup holds its username and email hostage until it is pruned. The
    # window is for finishing signup, not for one code: codes expire in EMAIL_CODE_TTL_MIN,
    # and the user can resend or re-signup to get a fresh one any time before the cutoff.
    UNVERIFIED_ACCOUNT_GRACE_HOURS: int = 48
    ENABLE_DEV_ENDPOINTS: bool = False         # local-only debug routes (e.g. /dev/artist-photo)
    # Peers whose forwarded-IP headers we believe (the ALB reaches tasks from a VPC-private
    # address). Anything else is treated as the client itself, headers ignored.
    TRUSTED_PROXY_CIDRS: str = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.0/8,::1/128,fc00::/7"
    YOUTUBE_API_KEY: str = ""                  # YouTube Data API v3 key (video metadata on import)


    # Sessions / devices
    MAX_DEVICES_PER_USER: int = 10             # concurrent sessions; oldest evicted past this

    # Push notifications (Firebase Cloud Messaging, HTTP v1)
    FCM_PROJECT_ID: str = ""
    FCM_CREDENTIALS_JSON: str = ""             # service-account JSON contents (from Secrets Manager)
    FCM_CREDENTIALS_PATH: str = ""             # alternative: path to the JSON file (local dev)

    # Rate limiting (fixed-window, per client IP, in Valkey)
    RATE_LIMIT_ENABLED: bool = True
    LOGIN_MAX_FAILURES: int = 5                # failed logins on an account before a captcha is required
    LOGIN_IP_MAX_FAILURES: int = 20            # failed logins on an account from one IP before that IP is locked
    LOGIN_LOCKOUT_SECONDS: int = 900           # window for both counters, and the IP lock's length

    # Posts & reviews
    POST_TEXT_LIMIT_FREE: int = 560
    POST_TEXT_LIMIT_LOUD: int = 1000        # basic
    POST_TEXT_LIMIT_DEAFENING: int = 2000   # pro
    REVIEW_TEXT_LIMIT_FREE: int = 5000
    REVIEW_TEXT_LIMIT_LOUD: int = 10000
    REVIEW_TEXT_LIMIT_DEAFENING: int = 20000
    SUBREVIEW_TEXT_LIMIT: int = 5000        # per category, flat (DEAFENING-only feature)
    REVIEW_TITLE_LIMIT: int = 255
    ORDERING_MAX_ITEMS: int = 50            # also: project reviews with >50 songs can't have a ranking
    ORDERING_MIN_ITEMS: int = 2

    # Post media (1 gif OR 1 video OR up to 4 photos)
    POST_MAX_PHOTOS: int = 4
    POST_IMAGE_MAX_DIM: int = 2048          # incoming transform caps the stored master
    POST_VIDEO_MAX_DIM: int = 1280
    POST_VIDEO_MAX_SECONDS: int = 60

    # Notifications (in-app coalesced in Postgres; push throttle state in Redis)
    NOTIF_PUSH_COOLDOWN_SEC: int = 900         # like digests: 15 min between pushes per target
    NOTIF_REPLY_PUSH_COOLDOWN_SEC: int = 180   # replies are higher-value -> shorter cooldown
    NOTIF_PUSH_STATE_TTL_SEC: int = 604800     # throttle state expires after a week of quiet
    NOTIF_GLOBAL_PUSH_CAP: int = 1             # max pushes per recipient per window (across all content)
    NOTIF_GLOBAL_PUSH_WINDOW_SEC: int = 60
    NOTIF_RECENT_ACTORS: int = 3               # sampled names for "X, Y and N others"

    # Mentions
    MENTION_MAX_PER_POST: int = 10             # mentions that notify per post (extras render but don't ping)
    MENTION_SUGGEST_LIMIT: int = 20            # picker default size (top affinity) and search cap

    # Search (self-hosted Meilisearch; see CLAUDE.md "Search" and infra/meilisearch/README.md).
    # Unset = off, so dev and tests fall back to Postgres FTS and need no service running.
    # Postgres FTS is unusably slow on the 32M-row catalog (ts_rank heap-fetches every match);
    # it stays fine for the small tables, which is why the fallback is still worth having.
    MEILISEARCH_URL: str = ""
    MEILISEARCH_API_KEY: str = ""              # search-scoped key; the master key never leaves the box
    # 15s, not 5s: a warm query is 11-300ms, but the FIRST query for a broad term after a
    # restart reads cold pages of a 60GB index and measured up to 7.5s. At 5s those cold
    # queries 503'd in production while the same query answered in 0.3s once warm. Still far
    # under Cloudflare's 60s edge timeout.
    MEILISEARCH_TIMEOUT: float = 15.0

    # Browse (discovery page; CDN-cached, non-personalized)
    BROWSE_FEATURED_SIZE: int = 20             # featured rail size (mixed types, popularity-sorted)
    BROWSE_POPULAR_SIZE: int = 40              # popular-now size (type-interleaved)
    BROWSE_HOT_POSTS_SIZE: int = 30            # global hot posts pulled from Valkey

    # Ads (client-side AdMob; server only exposes tunable cadence/enablement via /app-config)
    ADS_ENABLED: bool = True                   # master kill-switch for in-feed ads
    AD_FEED_INTERVAL: int = 10                 # free users see a native ad every N feed items

    # Feed & recommendation (Stage-1 candidate pool + ranking; see CLAUDE.md)
    FEED_TTL_SEC: int = 1800                    # current_feed list lifetime (30 min)
    FEED_PAGE_SIZE: int = 30                    # items served per page
    FEED_SEEN_MAX: int = 1500                   # capped per-user seen sorted set
    # candidate-pool caps per bucket (~1500 total: 43% in-network, 7% affinity-authored,
    # 15% network-likes, 33% discovery, 2% global)
    FEED_IN_NETWORK_MAX: int = 645
    FEED_AFFINITY_AUTHORED_MAX: int = 105       # posts by top-affinity accounts you don't follow
    FEED_NETWORK_LIKES_MAX: int = 225
    FEED_GLOBAL_MAX: int = 30
    FEED_DISCOVERY_TOP_ARTISTS: int = 20        # top artist affinities seeded into discovery
    FEED_DISCOVERY_SIMILAR_PER_ARTIST: int = 3  # similar artists pulled per seed artist
    FEED_DISCOVERY_REVIEWS_PER_ARTIST: int = 8  # hot reviews pulled per similar artist (20*3*8=480)
    FEED_IN_NETWORK_DAYS: int = 30              # how far back in-network posts are pulled
    FEED_AFFINITY_AUTHORED_DAYS: int = 30       # window for the affinity-authored pull
    FEED_CELEBRITY_DAYS: int = 7                # window for celebrity (pull-on-read) posts
    FEED_NETWORK_LIKES_DAYS: int = 30           # window for network-likes pull
    FEED_CELEBRITY_FOLLOWERS: int = 10000       # followers above which an author is pulled, not fanned out
    FEED_TOP_AFFINITY_USERS: int = 20           # most-interacted accounts seeding the network-likes bucket
    # Phase 2 fan-out-on-write
    FEED_FANOUT_TTL_SEC: int = 2592000          # 30d TTL on primary / network_likes / fans (reset on fetch)
    FEED_NETWORK_LIKES_CELEBRITY_FOLLOWERS: int = 5000  # likers above this skip the network-likes push
    FEED_CELEBRITY_MAX: int = 100               # cap on celebrity (pull-on-read) in-network posts
    FEED_FANOUT_CHUNK: int = 500                # follower/fan ids per fan-out pipeline batch
    # ranking factors
    FEED_BUCKET_WEIGHT_IN_NETWORK: float = 1.5
    FEED_BUCKET_WEIGHT_AFFINITY_AUTHORED: float = 1.3  # above network-likes, below an explicit follow
    FEED_BUCKET_WEIGHT_NETWORK_LIKES: float = 1.2
    FEED_BUCKET_WEIGHT_DISCOVERY: float = 1.0
    FEED_BUCKET_WEIGHT_GLOBAL: float = 0.8
    FEED_RECENCY_DECAY_K: float = 0.1           # recency = 1 / (1 + k * hours_old)
    FEED_CONTENT_BOOST: float = 1.2             # extra weight for discovery-bucket reviews
    # diversity caps in the final list
    FEED_MAX_PER_AUTHOR: int = 3
    FEED_MAX_PER_ARTIST: int = 5                # reviews per artist (a review counts for all its artists)
    # discovery per-artist hot-reviews cache
    FEED_ARTIST_HOT_REVIEWS_SIZE: int = 100
    FEED_ARTIST_HOT_REVIEWS_TTL_SEC: int = 86400   # 24h
    # popularity (Reddit-hot) interaction weights: comment > repost > like
    POPULARITY_WEIGHT_LIKE: float = 1.0
    POPULARITY_WEIGHT_REPOST: float = 3.0
    POPULARITY_WEIGHT_COMMENT: float = 4.0
    # Review/reply "popular" ranking boosts (multiplicative on popularity_score). Premium
    # gets a thumb on the scale; followed authors are lifted, top-affinity ones more so.
    REVIEW_BOOST_LOUD: float = 1.15
    REVIEW_BOOST_DEAFENING: float = 1.4
    REVIEW_BOOST_FOLLOW: float = 1.6
    REVIEW_BOOST_TOP_AFFINITY: float = 1.5      # extra factor, stacks on the follow boost
    REVIEW_RANK_CANDIDATES: int = 300           # popularity-window size re-ranked in-app per page
    REVIEW_HISTORY_MAX: int = 50                # versions returned by /reviews/{id}/history
    PINNED_REVIEWS_CAP: int = 5                  # max posts/reviews a user can pin to their profile
    FAVORITES_PER_TYPE: int = 10                 # profile favourites per category (artists, albums, ...)
    # Messaging
    # One event loop per Celery worker process, so DB and Redis pools survive between tasks
    # (audit D12). Off = a fresh loop and fresh connections for every task (the old way).
    CELERY_PERSISTENT_LOOP: bool = False
    MESSAGE_TEXT_MAX: int = 5000
    # YouTube resolve budget (audit D9). The Data API allows 10,000 units a day for the whole
    # app (reset at midnight Pacific); each new resolve costs 1. Per user per day: staff are
    # told at the soft limit, the user stops at the hard limit until approved, and approved
    # (trusted) contributors stop at their own cap. App-wide: staff warned, then resolves stop.
    YT_RESOLVE_SOFT_LIMIT: int = 100
    YT_RESOLVE_HARD_LIMIT: int = 200
    YT_RESOLVE_TRUSTED_LIMIT: int = 1000
    YT_RESOLVE_GLOBAL_WARN: int = 7000
    YT_RESOLVE_GLOBAL_STOP: int = 9000
    YT_METADATA_CACHE_SEC: int = 86400
    # Where staff alerts are also emailed, in case the app's own notifications don't arrive.
    STAFF_ALERT_EMAIL: str = "marius-gabriel.budai@musicrant.app"
    # Message requests (audit D7): new requests to people who don't follow you, per 24h, and
    # how long a declined request stops the same sender opening another.
    DM_REQUESTS_PER_DAY: int = 20
    DM_DECLINE_COOLDOWN_DAYS: int = 30
    MESSAGE_EDIT_WINDOW_MINUTES: int = 15
    MESSAGE_IMAGE_MAX_DIM: int = 2048
    MESSAGE_VIDEO_MAX_DIM: int = 1280
    MESSAGE_VIDEO_MAX_SECONDS: int = 60
    MESSAGES_PAGE_SIZE: int = 30
    CONVERSATIONS_PAGE_SIZE: int = 20
    MAX_GROUP_PARTICIPANTS: int = 250  # Instagram/Messenger's cap; iMessage 32, WhatsApp 1024
    PRESENCE_TTL_SEC: int = 30                    # focus/presence heartbeat expiry in Redis
    WS_HEARTBEAT_SEC: int = 25                    # server ping interval to keep the socket alive
    # user-to-user affinity: additive, time-decayed. On each interaction
    # score = score*exp(-ln2 * dt / halflife) + weight; decayed again on read.
    AFFINITY_HALFLIFE_DAYS: float = 14.0
    AFFINITY_WEIGHT_LIKE: float = 1.0
    AFFINITY_WEIGHT_REPOST: float = 3.0
    AFFINITY_WEIGHT_COMMENT: float = 4.0
    # saturating squash for the ranking multiplier: mult = 1 + K * s/(s+C) (bounded 1..1+K)
    AFFINITY_MULT_K: float = 4.0
    AFFINITY_MULT_C: float = 8.0
    # global hot-posts Beat job
    GLOBAL_HOT_WINDOW_DAYS: int = 7
    GLOBAL_HOT_SIZE: int = 1000
    GLOBAL_HOT_MAX_PER_ARTIST: int = 3          # diversity cap in the global viral set

    # Bookmarks / reports
    BOOKMARK_CATEGORY_CAP: int = 50            # folders per user
    BOOKMARK_FOLDER_ITEM_CAP: int = 100        # bookmarks per folder
    REPORT_REASON_MAX: int = 1000

    # Sharing / deep links (served by app/api/links.py, behind Cloudflare)
    APP_BASE_URL: str = "https://musicrant.app"

    # Edge cache invalidation. Detail/list responses are cached by Cloudflare (see core/cache.py);
    # when an object's vital data changes we purge its URLs instead of waiting out s-maxage.
    # Unset = purging is skipped (local/dev), and the TTL alone applies.
    API_BASE_URL: str = "https://api.musicrant.app"
    CLOUDFLARE_ZONE_ID: str = ""
    CLOUDFLARE_API_TOKEN: str = ""
    IOS_APP_ID: str = "8BA3H8C69Q.app.musicrant"                        # "TEAMID.com.musicrant.app" (for apple-app-site-association)
    IOS_APP_STORE_ID: str = ""                  # numeric App Store id (App Store URL)
    ANDROID_PACKAGE_NAME: str = "app.musicrant"              # "app.musicrant" (assetlinks.json)
    # Local debug keystore for now; append the Play App Signing key when the app is on Play.
    ANDROID_CERT_FINGERPRINTS: str = "79:70:03:5C:79:41:22:37:54:D5:38:2A:6F:2D:64:55:34:B5:33:DF:8F:EE:09:80:AD:CC:77:00:01:61:8B:F7"         # comma-separated SHA-256 signing fingerprints
    APP_STORE_URL: str = "https://apps.apple.com/app/musicrant"
    PLAY_STORE_URL: str = "https://play.google.com/store/apps/details?id=app.musicrant"
    OG_SITE_NAME: str = "MusicRANT"
    OG_SHARE_IMAGE_URL: str = ""               # PLACEHOLDER: paste the 1200x630 share image URL here

    # Subscriptions (RevenueCat webhooks set the subscription_* columns)
    REVENUECAT_WEBHOOK_AUTH: str = ""          # shared secret expected in the webhook Authorization header
    # Sandbox (TestFlight / license-tester) purchases are free. False = they only apply to
    # staff accounts, so testers can't grant themselves premium; True for a staging server.
    REVENUECAT_ALLOW_SANDBOX: bool = False
    # Paid subs past subscription_expires_at by this long with no EXPIRATION webhook are
    # dropped by the daily sweep (covers a lost webhook; the gap covers store billing retry).
    SUBSCRIPTION_EXPIRY_GRACE_DAYS: int = 3
    REVENUECAT_ENTITLEMENT_BASIC: str = "loud"      # RevenueCat entitlement id for LOUD (basic)
    REVENUECAT_ENTITLEMENT_PRO: str = "deafening"   # RevenueCat entitlement id for DEAFENING (pro)
    FOUNDER_CUTOFF: str = ""                    # ISO date (YYYY-MM-DD); purchases on/before get is_founder. "" = disabled

    @model_validator(mode="after")
    def _validate_secrets(self):
        """Refuse to start with a missing or placeholder signing key. An empty or
        well-known SECRET_KEY means every JWT and verification-code HMAC is forgeable."""
        if not self.SECRET_KEY:
            raise ValueError(
                "SECRET_KEY is empty. Set a random 256-bit secret (JWTs are signed with it)."
            )
        if self.SECRET_KEY == _PLACEHOLDER_SECRET:
            raise ValueError(
                "SECRET_KEY is still the sample placeholder. Generate a real secret "
                "(e.g. `python -c \"import secrets; print(secrets.token_urlsafe(64))\"`) "
                "and set it in .env / Secrets Manager before running."
            )
        return self


settings = Settings()
