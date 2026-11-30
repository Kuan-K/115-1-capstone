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
  live room, gift, and per-user rate limit, then stores and broadcasts a unique
  server-generated `event_id`.
- `gift_events` is additive and does not rewrite existing user, session, stream,
  or message records. Gift prices are display-only; there is no wallet,
  deduction, payment, or billing flow.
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
connection manager assume a single Uvicorn worker.
