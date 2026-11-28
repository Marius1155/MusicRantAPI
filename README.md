<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/readme/banner-dark.png">
    <img src="docs/readme/banner-light.png" alt="MusicRANT" width="640">
  </picture>
</p>

<p align="center">
  <b>A social network for music: rate and review albums, songs, music videos and live performances, follow people whose taste you trust, and talk about it.</b>
</p>

<p align="center">
  <img alt="Kotlin" src="https://img.shields.io/badge/Kotlin-Compose%20Multiplatform-7F52FF?logo=kotlin&logoColor=white">
  <img alt="Swift" src="https://img.shields.io/badge/Swift-iOS%20bridges-F05138?logo=swift&logoColor=white">
  <img alt="Python" src="https://img.shields.io/badge/Python-FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-RDS-4169E1?logo=postgresql&logoColor=white">
  <img alt="AWS" src="https://img.shields.io/badge/AWS-ECS%20Fargate-FF9900?logo=amazonwebservices&logoColor=white">
  <img alt="Status" src="https://img.shields.io/badge/status-pre--launch-555">
</p>

<p align="center">
  <a href="https://github.com/Marius1155/MusicRantApp"><b>Mobile app</b></a> ·
  <a href="https://github.com/Marius1155/MusicRantAPI"><b>Backend API</b></a>
</p>

---

MusicRANT is a solo-built, full-stack product: an iOS + Android app sharing one Kotlin codebase, and a FastAPI backend running on AWS that serves a catalog of **~27M songs, ~3.6M albums and ~1.8M artists** derived from MusicBrainz.

| | Mobile client | Backend |
|---|---|---|
| **Repo** | [`MusicRantApp`](https://github.com/Marius1155/MusicRantApp) | [`MusicRantAPI`](https://github.com/Marius1155/MusicRantAPI) |
| **Language** | Kotlin (+ Swift for iOS platform bridges) | Python 3.12 |
| **Size** | ~46k lines | ~29k lines, 220+ endpoints, 88 migrations, 60+ test modules |
| **Core stack** | Compose Multiplatform, Ktor, Koin, Coil 3, kotlinx-serialization | FastAPI, SQLAlchemy 2.0 async, asyncpg, Celery, Redis/Valkey |

## What the app does

- **Reviews and ratings.** Half-star ratings and written reviews for albums, singles, EPs, songs, alternate covers, music videos, live performances and events. Every page shows the rating histogram; premium users add per-category ratings (lyrics, production, …) that aggregate into a breakdown everyone can see. Re-reviewing keeps a history and swaps the old rating out of the aggregates.
- **Posts and threads.** Twitter-style posts, replies, reposts, bookmarks and @mentions, with mixed photo + video + GIF media, ranked "orderings" (your top 5 albums of the year), and edit windows by tier.
- **Personalised feed.** A three-stage recommender (candidate collection → ranking → filtering) that blends five sources: people you follow, accounts you interact with most, what those accounts liked, reviews of artists similar to the ones you love, and a global viral set.
- **Messaging.** Real-time DMs and group chats over WebSockets: typing indicators, read receipts, reactions, replies, GIFs, media, message requests from non-followers, invite links, and push notifications when you're offline.
- **Catalog.** Album, song, artist, music video, performance and event pages with cover art, adaptive colour palettes extracted from the artwork, 30-second previews, and links to every streaming service. Users can contribute music videos, performances and alternate covers through a moderation queue.
- **Search.** Instant, typo-tolerant search across the whole catalog plus users and posts.
- **Profiles.** Followers, favourites, a "Profile Studio" with presets, custom accent colours and banners, and tier badges.
- **Monetisation.** Free tier with native ads; **LOUD** and **DEAFENING** subscriptions (ad-free, larger limits, sub-ratings, profile customisation) driven by RevenueCat webhooks.
- **Moderation and admin.** Report queues, cover approval, contributor limits, user actions, audit log, all inside the app for staff accounts.

## Architecture

```mermaid
flowchart LR
    subgraph Client["Mobile client (Kotlin Multiplatform)"]
        UI["Compose UI<br/>iOS + Android"] --> VM[ViewModels] --> Repo[Repositories]
        Repo --> Ktor["Ktor HTTP + WebSocket"]
    end

    Ktor --> CF[Cloudflare]
    CF --> ALB[ALB]

    subgraph AWS
        ALB --> API["FastAPI<br/>REST + WebSocket<br/>(ECS Fargate)"]
        API --> PG[(Postgres<br/>app DB)]
        API --> VK[(Valkey<br/>feeds, sessions, pub/sub)]
        API --> MS[(Meilisearch<br/>32M docs)]
        API --> SQS[[SQS]] --> W["Celery workers<br/>4 queues"]
        W --> PG
        Mirror[(MusicBrainz<br/>mirror DB)] --> W
        API --> S3[(S3)] --> CDN[CloudFront]
        S3 --> MC[MediaConvert]
    end

    W --> Apple[Apple Music API]
    W --> YT[YouTube API]
    W --> CAA[Cover Art Archive]
    W --> FCM[FCM / APNs]
```

## Backend highlights

**One async deployable.** A single FastAPI app serves both REST and WebSockets. Horizontal scaling works without sticky sessions because each instance subscribes to per-user Redis pub/sub channels; whichever instance holds a user's socket delivers the message.

**Catalog pipeline.** MusicBrainz bulk dumps load into a separate mirror database; a derivation stage turns ~39M recordings into the app's own schema: songs deduplicated by canonical ISRC, albums by release group, Various-Artists junk filtered out, credits ordered, genres from tag votes. A ledger-based incremental sync (plan → drain → finalize) applies each new dump so a failed chunk can never be skipped past the watermark.

**Lazy enrichment.** Nothing is bulk-fetched from paid or rate-limited APIs. The first time someone opens an album, workers fetch cover art, extract a 12-colour adaptive palette, look up Apple Music previews and links, and cache them; a token bucket keeps Apple calls inside the quota.

**Search at scale.** Postgres full-text search measured >30s for common words at this size, and managed search engines cost $200–12,000/month at 32M documents. Search moved to a self-hosted, disk-backed Meilisearch with three separate indexes (catalog, users, posts) so account deletion can never touch catalog data.

**Feed ranking.** `popularity × affinity × source weight × recency × content boost`, where popularity is a Reddit-style hot score and user-to-user affinity is an exponentially time-decayed interaction score (14-day half-life) decayed again on read, so stale relationships fade without a sweep job. Fan-out on write for regular users, pull at read time for accounts with >10k followers.

**Media.** Clients upload straight to a quarantine S3 bucket with presigned URLs; the server validates, re-encodes images into renditions, transcodes video with AWS MediaConvert, and publishes to a private bucket served through CloudFront with signed URLs. No upload bytes pass through the API.

**Security.** Argon2id password hashing, rotating refresh tokens with reuse detection, per-session revocation, native Google and Apple sign-in with nonce checks, hCaptcha and per-route rate limits, GDPR account deletion, and a pre-launch security audit with fixes tracked to closure.

**Delivery.** Push to `main` runs the test suite in GitHub Actions, builds the image to ECR, and rolls ECS services through AWS OIDC (no stored AWS keys). Scheduled jobs run on Celery Beat (with an EventBridge + Lambda path ready behind a flag); CloudWatch alarms cover the queues and workers.

## Client highlights

**Shared Kotlin, native feel.** ~90% of the client is shared Kotlin in `shared/commonMain`; platform code sits behind `expect`/`actual` for the camera, video playback and on-device trimming (Media3 / AVFoundation), secure token storage (EncryptedSharedPreferences / Keychain), push, ads, sharing and native sign-in. Swift is limited to the iOS bridges for Google/Apple sign-in and AdMob.

**Networking.** Ktor with a bearer-auth plugin that refreshes expired tokens transparently and retries, FastAPI errors mapped into typed exceptions, and a WebSocket client that re-authenticates on reconnect.

**Media pipeline.** An in-app camera, image cropper, video trim/crop/compression on device, and a background `PostUploader` that drives presigned uploads and survives leaving the composer.

**Navigation and state.** Per-tab back stacks with a persistent tab bar, ViewModels per screen, an offline cache so feeds and pages open instantly, and a theme system with light/dark modes and per-user accent colours.

## Repository layout

<details>
<summary><b>MusicRantApp</b></summary>

```
androidApp/               Android entry point, manifest, FCM service
iosApp/                   Xcode project, SwiftUI host, Swift sign-in and ads bridges
shared/src/
  commonMain/kotlin/app/musicrant/
    core/                 networking, auth, storage, platform expect/actuals, offline cache
    data/<feature>/       API clients, DTOs, repositories
    feature/<feature>/    screens + ViewModels (feed, reviews, messaging, profile, admin, …)
    ui/                   theme, typography, shared components
  androidMain/ iosMain/   platform implementations
```
</details>

<details>
<summary><b>MusicRantAPI</b></summary>

```
app/
  api/                    routers (auth, reviews, feed, messaging, search, admin, …)
  schemas/                Pydantic request/response models
  models/                 SQLAlchemy models
  services/               business logic (feed, ratings, messaging, media, merges, …)
  imports/                MusicBrainz mirror → app schema derivation
  search/                 Meilisearch indexing and queries
  workers/                Celery tasks (fan-out, enrichment, imports, notifications, video)
  integrations/           Apple Music, YouTube, S3/CloudFront, FCM, email, captcha, social auth
  ws.py                   WebSocket connection manager
alembic/                  database migrations
infra/                    ECS task definitions, SAM/Lambda, CloudFormation, alarms
scripts/                  catalog import, dump sync, backfills
tests/                    pytest suite
```
</details>

## Running locally

**Client** — requires Android Studio and Xcode.

```bash
# optional: enables the GIF picker
echo "giphy.apiKey=YOUR_KEY" >> local.properties

./gradlew :androidApp:assembleDebug          # Android
open iosApp/iosApp.xcodeproj                 # iOS, run from Xcode
./gradlew :shared:testAndroidHostTest        # tests
```

Firebase config files (`google-services.json`, `GoogleService-Info.plist`) are not committed; add your own from the Firebase console for push notifications.

**Backend** — requires Python 3.12, Postgres 16 and Redis.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# create .env with DATABASE_URL, MIRROR_DATABASE_URL, REDIS_URL, SECRET_KEY
# (full list in app/core/config.py)
alembic upgrade head
uvicorn main:app --reload
pytest
```

---

<p align="center">Designed and built by <a href="https://github.com/Marius1155">Marius Gabriel Budai</a>.</p>
