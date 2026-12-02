# Capstone Live — AI Handoff

## Current architecture

- FastAPI serves the static HTML, CSS, and JavaScript frontend and uses SQLite
  for accounts, sessions, stream rooms, chat messages, and gift events.
- Streamer and viewer pages share `frontend/stream.html` and
  `frontend/js/stream.js`.
- Chat and gift events share the same authenticated, same-origin
  `/ws/streams/{stream_id}` WebSocket and per-stream connection manager.
- LiveKit remains responsible for live audio/video; the gift overlay is a
  pointer-events-free layer inside the video stage.

## Virtual gifts

- `backend/gifts.py` is the authoritative gift catalog. The authenticated
  `GET /api/gifts` endpoint exposes the same data used by gift-event validation.
- Clients send `gift.send` with a catalog `gift_id` and may include a UUID
  `request_id` for idempotent retries. The server verifies the active session,
  live room, gift, host restriction, and per-user rate limit. A successful send
  charges the catalog price and atomically stores `gift_events` plus a wallet
  ledger entry before broadcasting a unique server-generated `event_id`.
- `wallets` and `wallet_transactions` are additive SQLite tables. New accounts
  receive 100,000 demo Coins in the registration transaction; startup
  `INSERT OR IGNORE` backfills existing users without reissuing Coins. Top-ups
  use `POST /api/wallet/topups`, positive integer amounts (maximum 1,000,000),
  and a UUID idempotency key.
- Gift debit uses `BEGIN IMMEDIATE` and a conditional balance update; wallet
  debit, `gift_events`, and the corresponding ledger entry roll back together.
  A gift is broadcast only after the database transaction commits. No real
  payment provider or cash value is involved.
- `GET /api/rooms/{stream_id}/leaderboard` aggregates successful gift ledger
  entries for the current live stream, orders ties by username then user ID,
  and returns at most five entries. The current `stream_rooms.id` is
  `AUTOINCREMENT` and ended rooms cannot restart, so it uniquely scopes a live
  session. Ended-stream leaderboard requests are rejected; pre-wallet gift
  events are not assigned retroactive values.
- The existing stream WebSocket broadcasts `gift.leaderboard` only to that
  stream and sends `wallet.balance` only to sockets authenticated as the
  sender. The frontend also reloads the authoritative leaderboard on socket
  reconnect.
- `frontend/js/wallet.js` owns the shared account header, balance, and demo
  top-up modal for the home and stream pages.
- `frontend/js/gift-overlay.js` owns the two-region scheduler (up to five
  animations per region), bounded FIFO queue,
  timer cleanup, duplicate-event suppression, and the 5-second display plus
  0.4-second fade. Queue overflow is reported to the viewer instead of silently
  dropping the animation.
- The gift panel is separate from the chat form: it occupies a right column on
  wide screens and moves below chat on narrower screens. The toggle is beside
  Send, and is hidden from the stream host.
- The backend rejects gifts sent by the host of the current stream; the host
  still receives viewers' gift events and animations.

## Channel subscriptions and gift subscriptions

- `channel_subscriptions` remains keyed by subscriber and streamer user IDs,
  independent of `stream_rooms.id`; it now stores `expires_at` and
  `paid_price`. The composite primary key prevents overlapping relations.
  Expiration is evaluated against UTC epoch seconds and extends by one UTC
  calendar month, clamping month-end dates (for example, January 31 to the
  final day of February).
- The one-time `legacy_subscription_grace_month` migration sets expiration for
  existing permanent subscriptions to one calendar month after the first
  startup that applies this migration. It does not charge existing members or
  repeat the grace period on later startups. Existing pending gift units stay
  in SQLite and receive their one-month validity only when assigned.
- Profile settings are served at `/profile` and `/api/profile`; members may
  update username and monthly price. The price range is 1–1,000,000 Coins and
  defaults to 1,000. Avatar uploads at `/api/profile/avatar` are limited to
  2 MB, allow JPEG/PNG/WebP input, verify/decode image content, enforce image
  dimensions, and re-encode to a generated 256×256 WebP file. Files live under
  `backend/data/avatars/`, are not stored in Git, and are served only through a
  database-checked user/avatar route.
- `POST /api/streamers/{streamer_user_id}/subscribe` derives the subscriber
  and price from the authenticated session and database, rejects
  self-subscriptions, and requires a UUID request ID. `BEGIN IMMEDIATE`
  serializes balance checks, wallet debit, subscription upsert, and ledger
  insert; all changes roll back together. The `wallet_transactions` unique
  `(user_id, idempotency_key)` constraint makes retries safe. No external
  payment provider or auto-renewal is used.
- SQLite migration extends user, stream, and subscription rows without deleting
  them. To permit new `subscription` ledger entries and repeat gifted
  assignments after expiration, startup transactionally rebuilds only
  `wallet_transactions` and `gift_subscription_units`, copies all existing
  rows, and restores indexes/FKs. Gift subscriptions remain free and do not
  touch wallets; each recipient's one-month term begins at assignment.
- `GET /api/rooms/{stream_id}` includes the current subscription state and
  expiry, host avatar/price, stream description, `started_at`, and server time
  so refresh restores the UI and duration.
- Gift subscription requests accept a positive quantity up to
  `MAX_GIFT_SUBS_PER_REQUEST` (default 20, configurable from 1 to 20 in the
  environment) and a UUID request ID. A unique sender/request constraint makes
  retries idempotent. Batch creation and pending assignment use
  `BEGIN IMMEDIATE`; unit IDs define FIFO order and the subscription key
  prevents overlapping active subscriptions. Expired recipients can receive a
  later gift without losing prior batch history.
- `POST /api/rooms/{stream_id}/gift-subscriptions` obtains candidates from the
  LiveKit RoomService participant list, then checks accounts and existing
  subscriptions inside the write transaction. The sender and streamer are
  excluded. Assigned users receive `subscription.updated`; the sender and
  current room receive `gift_subscriptions.completed`.
- `GET /api/rooms/{stream_id}/presence` reads the server-side LiveKit
  participant list for the distinct viewer count. `POST` additionally checks
  that the authenticated user is actually a participant before attempting one
  FIFO pending assignment. The existing chat WebSocket is intentionally not
  treated as proof of watching; the frontend refreshes metrics on LiveKit
  participant events and every 15 seconds while connected. A successful
  pending assignment is explicitly reported as a free gifted subscription in
  the stream UI; the GET used on page load does not claim gifts or invoke the
  paid subscription endpoint. The viewer count is ephemeral and scoped by
  stream ID.
- The stream information bar uses the existing generated round avatar, the
  backend's `started_at`, and a share URL made only from the current origin and
  `/stream/{room_id}` path. No access token or session data is shared.
- Profile avatars are reused in the account header, Live Now cards, stream
  information bar, and chat messages. The backend attaches an `is_subscriber`
  flag to chat history/events; the frontend displays a crown only while the
  subscription is valid. No username border or subscriber-only chat behavior
  is implemented.
- Stream title/description edits use host-authorized `PATCH /api/rooms/{id}`
  and broadcast `stream.updated` over the existing stream WebSocket. The edit
  does not alter room status, `started_at`, LiveKit, chat, or gift state.
- `README.md` documents the current subscription and profile behavior.

## Validation

Run backend tests from the repository root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

The gift WebSocket rate limit is two gifts per second and ten per ten seconds
per user, in-memory like the existing chat limiter; this and the WebSocket
connection manager assume a single Uvicorn worker. Existing free gift events
remain intact but are excluded from wallet-backed leaderboard totals because
they have no historical price or wallet transaction.
