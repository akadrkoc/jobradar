# NAV pam-stilling-feed: integration notes

Official docs: https://navikt.github.io/pam-stilling-feed/
Terms of use: https://arbeidsplassen.nav.no/vilkar-api

The documentation does not cover every detail, so the behaviour below was
verified against the live API with the public development token in
December 2026. Where it differs from the docs, the observed behaviour wins.

## Endpoints

| Method | Path | Notes |
|--------|------|-------|
| GET | `/api/publicToken` | Plain text containing a rotating JWT. Development only. |
| GET | `/api/v1/feed` | Feed start. Send `If-Modified-Since` to choose the start time. |
| GET | `/api/v1/feed/{pageId}` | A feed page (reached through `next_url`). |
| GET | `/api/v1/feedentry/{uuid}` | Full ad details. |

All calls except `publicToken` need `Authorization: Bearer <token>`.

## Observed behaviour

- **Start time is required in practice.** Without `If-Modified-Since`,
  `/api/v1/feed` starts at the beginning of the feed (2023).
  The header uses HTTP date format in GMT, e.g. `Fri, 18 Dec 2026 12:00:00 GMT`.
- **Pages** hold up to 1000 items. On the last page `next_url` and `next_id`
  are `null`. The last page keeps growing as new changes arrive.
- **Conditional requests.** Re-requesting a page with
  `If-None-Match: <ETag>` returns `304 Not Modified` if the page is unchanged.
  The ETag must be sent exactly as received (without quotes).
- **Repeated ads.** Every change appends a new item, so one ad can occur many
  times (one page: 1000 items, 758 unique ads). The last item is the current
  state, so updates are applied before duplicate detection.
- **Inactive ads** are masked: title `"..."`, empty `businessName`. Their feed
  entry only contains `uuid`, `status` and `sistEndret` (no `ad_content`).
- **Feed entry body** lives under `ad_content` (the docs call it `json`).
- **Timestamps** are ISO 8601 with offset, e.g.
  `2026-12-18T13:00:03.925578+01:00`. `applicationDue` has no timezone.
- **Errors:** invalid token → 401, unknown entry → 404.
- **Rate limits** are not documented. The client retries 429/5xx and network
  errors with exponential backoff and limits pages per run.

## Data protection

- `contactList` (names, e-mails, phone numbers) is dropped when an entry is
  parsed, so it is never stored.
- Inactive ads must be removed from results immediately (terms of use).
- The client only follows relative `/api/v1/feed/...` URLs, so the bearer
  token cannot be sent to another host.

## Incremental sync

`NavClient.sync()` returns a `FeedCursor` to save between runs:

- after reading the last page: that page's URL **and** its ETag
  (next run: `304` if nothing changed);
- after hitting `max_pages`: the next unread page URL **without** an ETag.
