# 115-1-capstone

A starter project for a live-streaming application, with a FastAPI backend and
a static frontend.

## Run locally

From the project root, install the dependencies and start the development server:

```powershell
.\.venv\Scripts\python.exe -m pip install "fastapi[standard]"
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload
```

Open <http://127.0.0.1:8000> in a browser. The backend health endpoint is
available at <http://127.0.0.1:8000/api/health>.

## Project structure

- `backend/main.py`: FastAPI application, session authentication, SQLite schema,
  stream APIs, and real-time chat WebSocket.
- `frontend/`: Static HTML, CSS, and JavaScript served by the backend.
- `requirements.txt`: Python dependencies.
- `tests/`: Backend API and WebSocket tests.

## Live chat

- `GET /api/rooms/{stream_id}/messages?limit=50` returns recent chat history
  for the host or a viewer of a live stream.
- `WS /ws/streams/{stream_id}` uses the existing session cookie and requires a
  same-origin connection to an active stream.
- Send a JSON event such as
  `{"type":"chat.send","content":"Hello!"}`. The server validates and stores
  the message, then broadcasts a `chat.message` event only to that stream.
- Chat history is stored in the existing SQLite database. Schema initialization
  adds the messages table without replacing existing user or session data.
- Requests are attributed to the authenticated session; client-supplied user
  IDs and usernames are not used. Message length and send rate are limited.
- Logout and stream end close associated WebSocket connections. The in-memory
  connection manager and rate limiter are designed for the current single
  Uvicorn worker.

## Virtual gifts

- `GET /api/gifts` returns the authenticated, server-owned 10-item gift catalog.
- Send `{"type":"gift.send","data":{"gift_id":2,"request_id":"<uuid>"}}` over the
  existing stream WebSocket. The server validates the session, active stream,
  catalog ID, and rate limit; `request_id` makes retries idempotent.
- `gift.received` events are persisted in the additive `gift_events` table and
  broadcast only to that stream. Successful gifts debit the sender's virtual
  wallet using the server-owned catalog price; insufficient balances are
  rejected before an event is broadcast.
- Viewers can open a gift picker beside Send; it appears in a separate right
  column on wide screens and below chat on narrower screens. Stream hosts
  cannot send gifts to their own stream.
- The shared player overlay has left and right regions with up to five gifts
  each, then a bounded FIFO queue. Each gift shows its icon and sender name,
  remains for five seconds, and fades over 0.4 seconds.

## Virtual wallets and leaderboard

- Each account receives 100,000 demo Coins once. Startup migration uses
  `INSERT OR IGNORE` to initialize wallets for existing accounts without
  changing balances on later restarts.
- `GET /api/wallet/balance` reads the authenticated user's SQLite balance.
  `POST /api/wallet/topups` accepts a positive integer `amount` up to 1,000,000
  and a UUID `request_id`; repeated requests with the same ID cannot credit
  Coins twice. This is demo currency only, with no payment integration.
- Gift debit, `gift_events`, and the matching `wallet_transactions` ledger row
  commit in one SQLite `BEGIN IMMEDIATE` transaction. The wallet update is
  conditional on sufficient funds, and broadcasts only occur after commit.
- `GET /api/rooms/{stream_id}/leaderboard` returns the top five for that live
  stream. The leaderboard aggregates successful gift ledger entries, is
  refreshed after WebSocket reconnects, and is unavailable after the stream
  ends. Existing free gift events are not retroactively assigned prices.
- WebSocket `gift.leaderboard` updates are scoped to one stream. Private
  `wallet.balance` updates are sent only to that user's connected sockets.

## Channel subscriptions and gifted subscriptions

- `channel_subscriptions` stores subscriber/streamer user IDs, source, paid
  price, and UTC calendar-month expiration. Monthly prices are configurable
  from Profile Settings (1–1,000,000 Coins; default 1,000).
- `POST /api/streamers/{streamer_user_id}/subscribe` uses the session identity
  and a UUID request ID. The server reads the streamer price, then atomically
  debits the wallet, updates the subscription, and writes a subscription
  transaction. Retries are idempotent and active subscriptions are not charged
  twice; there is no auto-renewal or real payment provider.
- The one-time `legacy_subscription_grace_month` migration grants existing
  permanent subscriptions one free calendar month from the first deployment
  that runs the migration. It preserves their rows and never back-charges them.
- `POST /api/rooms/{stream_id}/gift-subscriptions` accepts a quantity and UUID
  request ID. It creates durable FIFO gift units, randomly assigns eligible
  LiveKit participants, and keeps any remainder pending for that streamer.
  Gifts remain free and do not debit the virtual wallet; their one-month
  expiration starts when they are assigned.
- Startup performs additive migrations and transactionally rebuilds only the
  wallet transaction and gift-unit tables when needed, copying their existing
  rows so subscription ledger types and repeat gifts after expiration are
  supported without discarding history.
- `GET`/`POST /api/rooms/{stream_id}/presence` query the LiveKit server-side
  participant list for viewer counts; the POST also verifies the current
  viewer before assigning one pending gift. The browser does not submit a
  viewer list. Counts are refreshed on LiveKit participant events and by a
  15-second heartbeat while connected.
- `MAX_GIFT_SUBS_PER_REQUEST` is configurable from 1 to 20 (default 20).
  Subscription updates, subscriber status for chat crowns, and stream metadata
  updates use the existing stream WebSocket; no new socket server is
  introduced.
- Profile Settings supports username, monthly price, and validated avatar
  uploads. Avatars are limited to 2 MB, decoded and re-encoded as generated
  256×256 WebP files under `backend/data/avatars/` (ignored by Git).
- Streamers can edit a 500-character stream description without restarting the
  room. Live Now cards show the streamer avatar and expandable description.
