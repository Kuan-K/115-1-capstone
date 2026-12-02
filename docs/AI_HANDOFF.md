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
