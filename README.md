<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/readme/banner-dark.png">
    <img src="docs/readme/banner-light.png" alt="MusicRANT" width="640">
  </picture>
</p>

<p align="center">
  <b>A social network for music: rate and review albums, songs, music videos and live performances, and follow people whose taste you trust.</b>
</p>

<p align="center">
  <img alt="Kotlin" src="https://img.shields.io/badge/Kotlin-Compose%20Multiplatform-7F52FF?logo=kotlin&logoColor=white">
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

A solo-built, full-stack product: one Kotlin codebase for iOS and Android, and a FastAPI backend on AWS serving a catalog of **~27M songs, ~3.6M albums and ~1.8M artists** built from MusicBrainz.

| | Mobile client | Backend |
|---|---|---|
| **Stack** | Kotlin, Compose Multiplatform, Ktor, Koin | Python, FastAPI, SQLAlchemy async, Celery |
| **Size** | ~46k lines | ~29k lines · 220+ endpoints · 88 migrations |

## Features

- **Reviews** — half-star ratings and written reviews for albums, songs, music videos, performances and events, with per-category ratings for premium users.
- **Social** — posts, replies, reposts, mentions and photo/video/GIF media.
- **Personalised feed** — a ranked mix of people you follow, accounts you interact with, and reviews of artists similar to the ones you like.
- **Messaging** — real-time DMs and group chats with reactions, read receipts and push notifications.
- **Search** — instant, typo-tolerant search across the full catalog, users and posts.
- **Profiles, subscriptions and moderation** — customisable profiles, two paid tiers, and in-app admin tools.

## Architecture

```mermaid
flowchart LR
    App["Mobile app<br/>Compose Multiplatform"] --> CF[Cloudflare] --> API["FastAPI<br/>REST + WebSocket<br/>ECS Fargate"]
    API --> PG[(Postgres)]
    API --> VK[(Valkey)]
    API --> MS[(Meilisearch)]
    API --> SQS[[SQS]] --> W[Celery workers]
    W --> MB[(MusicBrainz mirror)]
    API --> S3[(S3 + CloudFront)]
```

## Engineering highlights

- **Catalog pipeline** — turns MusicBrainz dumps (~39M recordings) into the app's schema, with deduplication and incremental syncs that can't skip a failed chunk.
- **Search at scale** — moved from Postgres full-text search (>30s on common words) to self-hosted Meilisearch across 32M documents.
- **Feed ranking** — a three-stage recommender with time-decayed affinity scores and a mix of push-on-write and pull-on-read.
- **Real-time messaging** — one async app serves REST and WebSockets, scaled horizontally through Redis pub/sub.
- **Media** — direct-to-S3 uploads, server-side image renditions, video transcoding with MediaConvert, signed CloudFront delivery.
- **Shared mobile code** — ~90% of the client is shared Kotlin; camera, video, secure storage, push and sign-in use native APIs on each platform.
- **Delivery** — tests and deploys run in GitHub Actions on every push to `main`, using AWS OIDC (no stored keys).

## License

Copyright © 2026 Marius Gabriel Budai. All rights reserved. Published for viewing only; see [LICENSE](LICENSE).
