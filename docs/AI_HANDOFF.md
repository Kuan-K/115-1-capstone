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

- Startup creates additive `channel_subscriptions`,
  `gift_subscription_batches`, and `gift_subscription_units` tables. A
  subscription is permanent in this phase and keyed by subscriber and streamer
  user IDs, independent of the current `stream_rooms.id`. The composite
  primary key prevents duplicate active subscriptions.
- `POST /api/streamers/{streamer_user_id}/subscribe` derives the subscriber
  from the session, rejects self-subscriptions, and returns the persisted
  status. `GET /api/rooms/{stream_id}` includes `is_subscribed`,
  `started_at`, and server time so a room refresh restores state and duration.
- Gift subscription requests accept a positive quantity up to
  `MAX_GIFT_SUBS_PER_REQUEST` (default 20, configurable from 1 to 20 in the
  environment) and a UUID request ID. A unique sender/request constraint makes
  retries idempotent. Batch creation and pending assignment use
  `BEGIN IMMEDIATE`; unit IDs define FIFO order and the subscription key
  prevents overlapping gifts or self/gift duplicates.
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
  participant events and every 15 seconds while connected. The viewer count
  is ephemeral and scoped by stream ID.
- The stream information bar uses the existing generated round avatar, the
  backend's `started_at`, and a share URL made only from the current origin and
  `/stream/{room_id}` path. No access token or session data is shared.
- Gift subscriptions are simulated: they have no price, expiration, renewal,
  wallet debit, badge, or subscriber-only chat behavior.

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
