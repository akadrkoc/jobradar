# NAV pam-stilling-feed: integration notes

Official docs: https://navikt.github.io/pam-stilling-feed/
Terms of use: https://arbeidsplassen.nav.no/vilkar-api

The documentation does not cover every detail, so the behaviour below was
verified against the live API with the public development token in
December 2026. Where it differs from the docs, the observed behaviour wins.

## Tokens

- **Personal token** (for regular use): ask NAV by email at
  nav.team.arbeidsplassen@nav.no, as described in the
  [API documentation](https://navikt.github.io/pam-stilling-feed/). NAV sends
  it through a one-time link that expires after 7 days; the token we received
  had no expiry date when we checked. Put it in `.env` as `NAV_TOKEN` (and
  in GitHub Secrets).
- **Public token**: rotates and is meant for experiments only. JobRadar
  fetches it when a command gets `--public-token`.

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

## Mapping to `JobPosting`

`to_job_posting()` in `sources/nav.py` is the only place that knows both NAV
field names and the domain model.

| `JobPosting` field | NAV source | Notes |
|--------------------|------------|-------|
| `external_id` | entry `uuid` | |
| `title` | `ad_content.title` | Required; the ad is skipped if missing. |
| `company` | `ad_content.employer.name` | |
| `locations` | `ad_content.workLocations[]` | `city`, `municipal`, `county`, `country`; 13% of ads have several. |
| `url` | `ad_content.link` | Falls back to `https://arbeidsplassen.nav.no/stillinger/stilling/{uuid}`. |
| `application_url` | `ad_content.applicationUrl` | Empty in about half of all ads; only http(s) URLs are kept. |
| `published_at` | `ad_content.published` | |
| `updated_at` | entry `sistEndret` | |
| `deadline` / `deadline_text` | `ad_content.applicationDue` | See below. |
| `description` | `ad_content.description` | HTML converted to plain text. |
| `employment_type` | `ad_content.engagementtype` | E.g. `Fast`, `Vikariat`, `Engasjement`, `Sesong`. |
| `status` | entry `status` | Unknown values are treated as inactive. |

`applicationDue` formats seen in a sample of 45 live ads:
`Snarest` (42%), `2026-12-29T00:00:00`, `2026-12-29`, `29.12.2026` and `""`.
Dates become `deadline`; other text (e.g. `Snarest`) is kept in
`deadline_text` so it can still be shown.

There is no remote-work field in the NAV ad; remote jobs must be detected
from the text.
