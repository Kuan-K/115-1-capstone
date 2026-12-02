import asyncio
import calendar
from collections import defaultdict, deque
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import hashlib
import json
import logging
import os
import random
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4
import warnings

from backend.gifts import GIFT_CATALOG, GIFTS_BY_ID
from fastapi import (
    Depends,
    File,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from dotenv import load_dotenv
from livekit import api
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field, StrictInt
from pwdlib import PasswordHash


# ========== Project configuration ==========

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
DB_DIR = BASE_DIR / "backend" / "data"
DB_PATH = DB_DIR / "app.db"
load_dotenv(BASE_DIR / ".env")

SESSION_COOKIE = "capstone_session"
SESSION_TTL = 7 * 24 * 60 * 60  # 7 days
LIVEKIT_TOKEN_TTL = timedelta(minutes=10)
INITIAL_WALLET_BALANCE = 100_000
MAX_TOPUP_AMOUNT = 1_000_000
MAX_WALLET_BALANCE = 1_000_000_000_000
DEFAULT_SUBSCRIPTION_PRICE = 1_000
MIN_SUBSCRIPTION_PRICE = 1
MAX_SUBSCRIPTION_PRICE = 1_000_000
MAX_AVATAR_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_AVATAR_DIMENSION = 4_096
MAX_AVATAR_PIXELS = 16_000_000
try:
    MAX_GIFT_SUBS_PER_REQUEST = int(
        os.getenv("MAX_GIFT_SUBS_PER_REQUEST", "20")
    )
except ValueError as error:
    raise RuntimeError(
        "MAX_GIFT_SUBS_PER_REQUEST must be an integer from 1 to 20"
    ) from error
if not 1 <= MAX_GIFT_SUBS_PER_REQUEST <= 20:
    raise RuntimeError(
        "MAX_GIFT_SUBS_PER_REQUEST must be an integer from 1 to 20"
    )

password_hasher = PasswordHash.recommended()
logger = logging.getLogger(__name__)


# ========== Database ==========

def add_calendar_month(timestamp: int) -> int:
    start = datetime.fromtimestamp(timestamp, timezone.utc)
    year = start.year + (1 if start.month == 12 else 0)
    month = 1 if start.month == 12 else start.month + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    expires_at = start.replace(year=year, month=month, day=day)
    return int(expires_at.timestamp())


def _rebuild_gift_subscription_units(conn):
    table = conn.execute("""
        SELECT sql FROM sqlite_master
        WHERE type = 'table' AND name = 'gift_subscription_units'
    """).fetchone()
    if table is None:
        return
    normalized_sql = " ".join(table["sql"].upper().split())
    if "UNIQUE(STREAMER_USER_ID, RECIPIENT_USER_ID)" not in normalized_sql:
        return

    conn.execute("DROP INDEX IF EXISTS idx_gift_subscription_units_pending")
    conn.execute("""
        CREATE TABLE gift_subscription_units_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            streamer_user_id INTEGER NOT NULL,
            status TEXT NOT NULL
                CHECK(status IN ('pending', 'assigned')),
            recipient_user_id INTEGER,
            created_at INTEGER NOT NULL,
            assigned_at INTEGER,
            CHECK(
                (status = 'pending'
                 AND recipient_user_id IS NULL
                 AND assigned_at IS NULL)
                OR
                (status = 'assigned'
                 AND recipient_user_id IS NOT NULL
                 AND assigned_at IS NOT NULL)
            ),
            FOREIGN KEY (batch_id)
                REFERENCES gift_subscription_batches(id) ON DELETE RESTRICT,
            FOREIGN KEY (batch_id, streamer_user_id)
                REFERENCES gift_subscription_batches(id, streamer_user_id)
                ON DELETE RESTRICT,
            FOREIGN KEY (streamer_user_id)
                REFERENCES users(id) ON DELETE RESTRICT,
            FOREIGN KEY (recipient_user_id)
                REFERENCES users(id) ON DELETE RESTRICT,
            FOREIGN KEY (recipient_user_id, streamer_user_id)
                REFERENCES channel_subscriptions(
                    subscriber_user_id, streamer_user_id
                ) ON DELETE RESTRICT
        )
    """)
    conn.execute("""
        INSERT INTO gift_subscription_units_new (
            id, batch_id, streamer_user_id, status,
            recipient_user_id, created_at, assigned_at
        )
        SELECT id, batch_id, streamer_user_id, status,
               recipient_user_id, created_at, assigned_at
        FROM gift_subscription_units
    """)
    conn.execute("DROP TABLE gift_subscription_units")
    conn.execute("""
        ALTER TABLE gift_subscription_units_new
        RENAME TO gift_subscription_units
    """)
    conn.execute("""
        CREATE INDEX idx_gift_subscription_units_pending
            ON gift_subscription_units(streamer_user_id, status, id)
    """)


def _rebuild_wallet_transactions(conn):
    table = conn.execute("""
        SELECT sql FROM sqlite_master
        WHERE type = 'table' AND name = 'wallet_transactions'
    """).fetchone()
    if table is None:
        return
    columns = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(wallet_transactions)"
        ).fetchall()
    }
    normalized_sql = " ".join(table["sql"].upper().split())
    if (
        "related_streamer_user_id" in columns
        and "subscription_expires_at" in columns
        and "'SUBSCRIPTION'" in normalized_sql
    ):
        return

    conn.execute("DROP INDEX IF EXISTS idx_wallet_transactions_user_created")
    conn.execute("""
        CREATE TABLE wallet_transactions_new (
            transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            transaction_type TEXT NOT NULL
                CHECK(transaction_type IN ('topup', 'gift', 'subscription')),
            amount INTEGER NOT NULL
                CHECK(typeof(amount) = 'integer' AND amount != 0),
            balance_after INTEGER NOT NULL
                CHECK(typeof(balance_after) = 'integer'
                      AND balance_after BETWEEN 0 AND 1000000000000),
            idempotency_key TEXT NOT NULL,
            related_gift_event_id TEXT UNIQUE,
            related_streamer_user_id INTEGER,
            subscription_expires_at INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, idempotency_key),
            CHECK(
                (transaction_type = 'topup' AND amount > 0
                 AND related_gift_event_id IS NULL
                 AND related_streamer_user_id IS NULL
                 AND subscription_expires_at IS NULL)
                OR
                (transaction_type = 'gift' AND amount < 0
                 AND related_gift_event_id IS NOT NULL
                 AND related_streamer_user_id IS NULL
                 AND subscription_expires_at IS NULL)
                OR
                (transaction_type = 'subscription' AND amount < 0
                 AND related_gift_event_id IS NULL
                 AND related_streamer_user_id IS NOT NULL
                 AND subscription_expires_at IS NOT NULL)
            ),
            FOREIGN KEY (user_id)
                REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (related_gift_event_id)
                REFERENCES gift_events(event_id) ON DELETE RESTRICT,
            FOREIGN KEY (related_streamer_user_id)
                REFERENCES users(id) ON DELETE RESTRICT
        )
    """)
    conn.execute("""
        INSERT INTO wallet_transactions_new (
            transaction_id, user_id, transaction_type, amount,
            balance_after, idempotency_key, related_gift_event_id,
            related_streamer_user_id, subscription_expires_at, created_at
        )
        SELECT transaction_id, user_id, transaction_type, amount,
               balance_after, idempotency_key, related_gift_event_id,
               NULL, NULL, created_at
        FROM wallet_transactions
    """)
    conn.execute("DROP TABLE wallet_transactions")
    conn.execute("""
        ALTER TABLE wallet_transactions_new
        RENAME TO wallet_transactions
    """)
    conn.execute("""
        CREATE INDEX idx_wallet_transactions_user_created
            ON wallet_transactions(user_id, created_at)
    """)


def migrate_database(conn):
    conn.execute("BEGIN IMMEDIATE")

    user_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(users)").fetchall()
    }
    if "avatar_filename" not in user_columns:
        conn.execute("ALTER TABLE users ADD COLUMN avatar_filename TEXT")
    if "subscription_price" not in user_columns:
        conn.execute(f"""
            ALTER TABLE users ADD COLUMN subscription_price INTEGER
                NOT NULL DEFAULT {DEFAULT_SUBSCRIPTION_PRICE}
                CHECK(subscription_price BETWEEN
                      {MIN_SUBSCRIPTION_PRICE} AND
                      {MAX_SUBSCRIPTION_PRICE})
        """)

    room_columns = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(stream_rooms)").fetchall()
    }
    if "description" not in room_columns:
        conn.execute("""
            ALTER TABLE stream_rooms ADD COLUMN description TEXT
                NOT NULL DEFAULT '' CHECK(length(description) <= 500)
        """)
    if "updated_at" not in room_columns:
        conn.execute("ALTER TABLE stream_rooms ADD COLUMN updated_at INTEGER")

    subscription_columns = {
        row["name"]
        for row in conn.execute(
            "PRAGMA table_info(channel_subscriptions)"
        ).fetchall()
    }
    if "expires_at" not in subscription_columns:
        conn.execute(
            "ALTER TABLE channel_subscriptions ADD COLUMN expires_at INTEGER"
        )
    if "paid_price" not in subscription_columns:
        conn.execute("""
            ALTER TABLE channel_subscriptions ADD COLUMN paid_price INTEGER
                NOT NULL DEFAULT 0
                CHECK(typeof(paid_price) = 'integer' AND paid_price >= 0)
        """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            migration_id TEXT PRIMARY KEY,
            applied_at INTEGER NOT NULL
        )
    """)
    grace_migration = conn.execute("""
        SELECT 1 FROM schema_migrations
        WHERE migration_id = 'legacy_subscription_grace_month'
    """).fetchone()
    if grace_migration is None:
        now = int(time.time())
        grace_end = add_calendar_month(now)
        conn.execute("""
            UPDATE channel_subscriptions
            SET expires_at = ?
            WHERE expires_at IS NULL
        """, (grace_end,))
        conn.execute("""
            INSERT INTO schema_migrations (migration_id, applied_at)
            VALUES ('legacy_subscription_grace_month', ?)
        """, (now,))

    _rebuild_gift_subscription_units(conn)
    _rebuild_wallet_transactions(conn)

@contextmanager
def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")

    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initialize_database():
    DB_DIR.mkdir(parents=True, exist_ok=True)

    with get_connection() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            avatar_filename TEXT,
            subscription_price INTEGER NOT NULL
                DEFAULT 1000
                CHECK(subscription_price BETWEEN 1 AND 1000000)
        );

        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            FOREIGN KEY (user_id)
                REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_sessions_user_id
            ON sessions(user_id);

        CREATE TABLE IF NOT EXISTS stream_rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            livekit_room_name TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 100),
            description TEXT NOT NULL DEFAULT ''
                CHECK(length(description) <= 500),
            updated_at INTEGER,
            host_user_id INTEGER NOT NULL,
            status TEXT NOT NULL
                CHECK(status IN ('created', 'live', 'ended')),
            created_at INTEGER NOT NULL,
            started_at INTEGER,
            ended_at INTEGER,
            FOREIGN KEY (host_user_id)
                REFERENCES users(id) ON DELETE RESTRICT
        );

        CREATE INDEX IF NOT EXISTS idx_stream_rooms_status_created
            ON stream_rooms(status, created_at);

        CREATE INDEX IF NOT EXISTS idx_stream_rooms_host_user_id
            ON stream_rooms(host_user_id);

        CREATE TABLE IF NOT EXISTS channel_subscriptions (
            subscriber_user_id INTEGER NOT NULL,
            streamer_user_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK(status = 'active'),
            source TEXT NOT NULL
                CHECK(source IN ('self', 'gift')),
            gift_sender_user_id INTEGER,
            created_at INTEGER NOT NULL,
            expires_at INTEGER,
            paid_price INTEGER NOT NULL DEFAULT 0
                CHECK(typeof(paid_price) = 'integer' AND paid_price >= 0),
            PRIMARY KEY (subscriber_user_id, streamer_user_id),
            CHECK(
                (source = 'self' AND gift_sender_user_id IS NULL)
                OR
                (source = 'gift' AND gift_sender_user_id IS NOT NULL)
            ),
            FOREIGN KEY (subscriber_user_id)
                REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (streamer_user_id)
                REFERENCES users(id) ON DELETE RESTRICT,
            FOREIGN KEY (gift_sender_user_id)
                REFERENCES users(id) ON DELETE RESTRICT
        );

        CREATE INDEX IF NOT EXISTS idx_channel_subscriptions_streamer
            ON channel_subscriptions(streamer_user_id, status);

        CREATE TABLE IF NOT EXISTS gift_subscription_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_user_id INTEGER NOT NULL,
            streamer_user_id INTEGER NOT NULL,
            request_id TEXT NOT NULL,
            requested_quantity INTEGER NOT NULL
                CHECK(typeof(requested_quantity) = 'integer'
                      AND requested_quantity BETWEEN 1 AND 20),
            assigned_quantity INTEGER NOT NULL DEFAULT 0
                CHECK(typeof(assigned_quantity) = 'integer'
                      AND assigned_quantity >= 0),
            pending_quantity INTEGER NOT NULL DEFAULT 0
                CHECK(typeof(pending_quantity) = 'integer'
                      AND pending_quantity >= 0),
            assigned_immediately INTEGER NOT NULL DEFAULT 0
                CHECK(typeof(assigned_immediately) = 'integer'
                      AND assigned_immediately >= 0),
            created_at INTEGER NOT NULL,
            UNIQUE(sender_user_id, request_id),
            CHECK(
                assigned_quantity + pending_quantity = requested_quantity
            ),
            CHECK(assigned_immediately <= assigned_quantity),
            UNIQUE(id, streamer_user_id),
            FOREIGN KEY (sender_user_id)
                REFERENCES users(id) ON DELETE RESTRICT,
            FOREIGN KEY (streamer_user_id)
                REFERENCES users(id) ON DELETE RESTRICT
        );

        CREATE TABLE IF NOT EXISTS gift_subscription_units (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            streamer_user_id INTEGER NOT NULL,
            status TEXT NOT NULL
                CHECK(status IN ('pending', 'assigned')),
            recipient_user_id INTEGER,
            created_at INTEGER NOT NULL,
            assigned_at INTEGER,
            CHECK(
                (status = 'pending'
                 AND recipient_user_id IS NULL
                 AND assigned_at IS NULL)
                OR
                (status = 'assigned'
                 AND recipient_user_id IS NOT NULL
                 AND assigned_at IS NOT NULL)
            ),
            FOREIGN KEY (batch_id)
                REFERENCES gift_subscription_batches(id) ON DELETE RESTRICT,
            FOREIGN KEY (batch_id, streamer_user_id)
                REFERENCES gift_subscription_batches(id, streamer_user_id)
                ON DELETE RESTRICT,
            FOREIGN KEY (streamer_user_id)
                REFERENCES users(id) ON DELETE RESTRICT,
            FOREIGN KEY (recipient_user_id)
                REFERENCES users(id) ON DELETE RESTRICT,
            FOREIGN KEY (recipient_user_id, streamer_user_id)
                REFERENCES channel_subscriptions(
                    subscriber_user_id, streamer_user_id
                ) ON DELETE RESTRICT
        );

        CREATE INDEX IF NOT EXISTS idx_gift_subscription_units_pending
            ON gift_subscription_units(streamer_user_id, status, id);

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stream_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            content TEXT NOT NULL CHECK(length(content) BETWEEN 1 AND 500),
            created_at INTEGER NOT NULL,
            FOREIGN KEY (stream_id)
                REFERENCES stream_rooms(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id)
                REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_messages_stream_id_id
            ON messages(stream_id, id);

        CREATE TABLE IF NOT EXISTS gift_events (
            event_id TEXT PRIMARY KEY,
            stream_id INTEGER NOT NULL,
            sender_id INTEGER NOT NULL,
            gift_id INTEGER NOT NULL,
            request_id TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(stream_id, sender_id, request_id),
            FOREIGN KEY (stream_id)
                REFERENCES stream_rooms(id) ON DELETE CASCADE,
            FOREIGN KEY (sender_id)
                REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_gift_events_stream_created
            ON gift_events(stream_id, created_at);

        CREATE TABLE IF NOT EXISTS wallets (
            user_id INTEGER PRIMARY KEY,
            balance INTEGER NOT NULL
                CHECK(typeof(balance) = 'integer'
                      AND balance BETWEEN 0 AND 1000000000000),
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            FOREIGN KEY (user_id)
                REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS wallet_transactions (
            transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            transaction_type TEXT NOT NULL
                CHECK(transaction_type IN ('topup', 'gift', 'subscription')),
            amount INTEGER NOT NULL
                CHECK(typeof(amount) = 'integer' AND amount != 0),
            balance_after INTEGER NOT NULL
                CHECK(typeof(balance_after) = 'integer'
                      AND balance_after BETWEEN 0 AND 1000000000000),
            idempotency_key TEXT NOT NULL,
            related_gift_event_id TEXT UNIQUE,
            related_streamer_user_id INTEGER,
            subscription_expires_at INTEGER,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, idempotency_key),
            CHECK(
                (transaction_type = 'topup' AND amount > 0
                 AND related_gift_event_id IS NULL
                 AND related_streamer_user_id IS NULL
                 AND subscription_expires_at IS NULL)
                OR
                (transaction_type = 'gift' AND amount < 0
                 AND related_gift_event_id IS NOT NULL
                 AND related_streamer_user_id IS NULL
                 AND subscription_expires_at IS NULL)
                OR
                (transaction_type = 'subscription' AND amount < 0
                 AND related_gift_event_id IS NULL
                 AND related_streamer_user_id IS NOT NULL
                 AND subscription_expires_at IS NOT NULL)
            ),
            FOREIGN KEY (user_id)
                REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (related_gift_event_id)
                REFERENCES gift_events(event_id) ON DELETE RESTRICT,
            FOREIGN KEY (related_streamer_user_id)
                REFERENCES users(id) ON DELETE RESTRICT
        );

        CREATE INDEX IF NOT EXISTS idx_wallet_transactions_user_created
            ON wallet_transactions(user_id, created_at);

        CREATE TABLE IF NOT EXISTS schema_migrations (
            migration_id TEXT PRIMARY KEY,
            applied_at INTEGER NOT NULL
        );
        """)
        migrate_database(conn)

    now = int(time.time())
    with get_connection() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO wallets
                (user_id, balance, created_at, updated_at)
            SELECT id, ?, ?, ? FROM users
        """, (INITIAL_WALLET_BALANCE, now, now))


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    yield


# ========== FastAPI application ==========

app = FastAPI(
    title="Capstone Live",
    lifespan=lifespan
)

app.mount(
    "/static",
    StaticFiles(directory=FRONTEND_DIR),
    name="static"
)


class Credentials(BaseModel):
    username: str
    password: str


class StreamRoomCreate(BaseModel):
    title: str
    description: str = ""


class StreamRoomUpdate(BaseModel):
    title: str
    description: str


class ProfileUpdate(BaseModel):
    username: str
    subscription_price: StrictInt = Field(
        ge=MIN_SUBSCRIPTION_PRICE,
        le=MAX_SUBSCRIPTION_PRICE,
    )


class WalletTopupRequest(BaseModel):
    amount: StrictInt = Field(gt=0, le=MAX_TOPUP_AMOUNT)
    request_id: UUID


class GiftSubscriptionRequest(BaseModel):
    quantity: StrictInt = Field(
        ge=1,
        le=MAX_GIFT_SUBS_PER_REQUEST,
    )
    request_id: UUID


class SubscriptionPurchaseRequest(BaseModel):
    request_id: UUID


def require_ajax(request: Request):
    # Basic protection for same-origin browser form requests.
    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        raise HTTPException(
            status_code=403,
            detail="請透過網站表單操作"
        )


def token_digest(token: str) -> str:
    return hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()


def user_avatar_url(user_id: int, filename: str | None):
    if not filename or not re.fullmatch(r"[a-f0-9]{32}\.webp", filename):
        return None
    return f"/api/users/{user_id}/avatar/{filename}"


def get_session_user(token: str | None):
    if not token:
        return None

    with get_connection() as conn:
        row = conn.execute("""
            SELECT users.id, users.username, users.avatar_filename,
                   users.subscription_price
            FROM sessions
            JOIN users ON sessions.user_id = users.id
            WHERE sessions.token_hash = ?
              AND sessions.expires_at > ?
        """, (
            token_digest(token),
            int(time.time())
        )).fetchone()

    if row is None:
        return None

    return {
        "id": row["id"],
        "username": row["username"],
        "avatar_url": user_avatar_url(
            row["id"],
            row["avatar_filename"],
        ),
        "subscription_price": row["subscription_price"],
    }


def create_livekit_token(room_name: str, user: dict, can_publish: bool):
    server_url = os.getenv("LIVEKIT_URL")
    api_key = os.getenv("LIVEKIT_API_KEY")
    api_secret = os.getenv("LIVEKIT_API_SECRET")

    if not server_url or not api_key or not api_secret:
        raise HTTPException(
            503,
            "LiveKit 尚未完成伺服器端設定"
        )

    token = (
        api.AccessToken(api_key, api_secret)
        .with_identity(str(user["id"]))
        .with_name(user["username"])
        .with_ttl(LIVEKIT_TOKEN_TTL)
        .with_grants(api.VideoGrants(
            room_join=True,
            room=room_name,
            can_publish=can_publish,
            can_subscribe=True,
            can_publish_data=False,
        ))
    )

    return {
        "server_url": server_url,
        "token": token.to_jwt()
    }


def get_stream_room(room_id: int):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM stream_rooms WHERE id = ?",
            (room_id,)
        ).fetchone()

    if row is None:
        raise HTTPException(404, "找不到直播間")

    return row


def get_active_channel_subscription(
    subscriber_user_id: int,
    streamer_user_id: int,
):
    now = int(time.time())
    with get_connection() as conn:
        row = conn.execute("""
            SELECT source, paid_price, expires_at
            FROM channel_subscriptions
            WHERE subscriber_user_id = ?
              AND streamer_user_id = ?
              AND status = 'active'
              AND (expires_at IS NULL OR expires_at > ?)
        """, (subscriber_user_id, streamer_user_id, now)).fetchone()
    return dict(row) if row is not None else None


def is_channel_subscribed(subscriber_user_id: int, streamer_user_id: int):
    return get_active_channel_subscription(
        subscriber_user_id,
        streamer_user_id,
    ) is not None


def _gift_batch_summary(row):
    return {
        "batch_id": row["id"],
        "total_gifted": row["requested_quantity"],
        "assigned_immediately": row["assigned_immediately"],
        "assigned_total": row["assigned_quantity"],
        "pending_gifts": row["pending_quantity"],
    }


def get_gift_subscription_batch(
    sender_user_id: int,
    streamer_user_id: int,
    request_id: str,
    quantity: int,
):
    with get_connection() as conn:
        row = conn.execute("""
            SELECT *
            FROM gift_subscription_batches
            WHERE sender_user_id = ? AND request_id = ?
        """, (sender_user_id, request_id)).fetchone()

    if row is None:
        return None
    if (
        row["streamer_user_id"] != streamer_user_id
        or row["requested_quantity"] != quantity
    ):
        raise GiftSubscriptionIdempotencyConflict
    return _gift_batch_summary(row)


class GiftSubscriptionIdempotencyConflict(Exception):
    pass


class GiftSubscriptionStreamEnded(Exception):
    pass


def create_gift_subscription_batch(
    stream_id: int,
    sender_user_id: int,
    quantity: int,
    request_id: str,
    participant_user_ids: set[int],
):
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("""
            SELECT *
            FROM gift_subscription_batches
            WHERE sender_user_id = ? AND request_id = ?
        """, (sender_user_id, request_id)).fetchone()
        if existing is not None:
            if (
                existing["streamer_user_id"] != _streamer_for_room(
                    conn, stream_id
                )
                or existing["requested_quantity"] != quantity
            ):
                raise GiftSubscriptionIdempotencyConflict
            return {
                **_gift_batch_summary(existing),
                "assigned_user_ids": [],
                "duplicate": True,
            }

        room = conn.execute("""
            SELECT host_user_id
            FROM stream_rooms
            WHERE id = ? AND status = 'live'
        """, (stream_id,)).fetchone()
        if room is None:
            raise GiftSubscriptionStreamEnded
        streamer_user_id = room["host_user_id"]

        candidate_ids = {
            user_id for user_id in participant_user_ids
            if user_id not in (sender_user_id, streamer_user_id)
        }
        if candidate_ids:
            placeholders = ",".join("?" for _ in candidate_ids)
            valid_users = {
                row["id"]
                for row in conn.execute(
                    f"SELECT id FROM users WHERE id IN ({placeholders})",
                    tuple(candidate_ids),
                ).fetchall()
            }
            subscribed_users = {
                row["subscriber_user_id"]
                for row in conn.execute("""
                    SELECT subscriber_user_id
                    FROM channel_subscriptions
                    WHERE streamer_user_id = ? AND status = 'active'
                      AND (expires_at IS NULL OR expires_at > ?)
                """, (streamer_user_id, int(time.time()))).fetchall()
            }
            eligible_user_ids = list(
                valid_users - subscribed_users
            )
        else:
            eligible_user_ids = []

        selected_user_ids = random.SystemRandom().sample(
            eligible_user_ids,
            min(quantity, len(eligible_user_ids)),
        )
        created_at = int(time.time())
        expires_at = add_calendar_month(created_at)
        batch_id = conn.execute("""
            INSERT INTO gift_subscription_batches (
                sender_user_id, streamer_user_id, request_id,
                requested_quantity, pending_quantity, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            sender_user_id,
            streamer_user_id,
            request_id,
            quantity,
            quantity,
            created_at,
        )).lastrowid

        assigned_user_ids = []
        for recipient_user_id in selected_user_ids:
            cursor = conn.execute("""
                INSERT INTO channel_subscriptions (
                    subscriber_user_id, streamer_user_id, status, source,
                    gift_sender_user_id, created_at, expires_at, paid_price
                )
                VALUES (?, ?, 'active', 'gift', ?, ?, ?, 0)
                ON CONFLICT(subscriber_user_id, streamer_user_id) DO UPDATE
                SET status = 'active',
                    source = 'gift',
                    gift_sender_user_id = excluded.gift_sender_user_id,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at,
                    paid_price = 0
                WHERE channel_subscriptions.expires_at IS NOT NULL
                  AND channel_subscriptions.expires_at <= ?
            """, (
                recipient_user_id,
                streamer_user_id,
                sender_user_id,
                created_at,
                expires_at,
                created_at,
            ))
            if cursor.rowcount == 0:
                continue
            conn.execute("""
                INSERT INTO gift_subscription_units (
                    batch_id, streamer_user_id, status,
                    recipient_user_id, created_at, assigned_at
                )
                VALUES (?, ?, 'assigned', ?, ?, ?)
            """, (
                batch_id,
                streamer_user_id,
                recipient_user_id,
                created_at,
                created_at,
            ))
            assigned_user_ids.append(recipient_user_id)

        pending_quantity = quantity - len(assigned_user_ids)
        conn.executemany("""
            INSERT INTO gift_subscription_units (
                batch_id, streamer_user_id, status, created_at
            )
            VALUES (?, ?, 'pending', ?)
        """, [
            (batch_id, streamer_user_id, created_at)
            for _ in range(pending_quantity)
        ])
        conn.execute("""
            UPDATE gift_subscription_batches
            SET assigned_quantity = ?,
                pending_quantity = ?,
                assigned_immediately = ?
            WHERE id = ?
        """, (
            len(assigned_user_ids),
            pending_quantity,
            len(assigned_user_ids),
            batch_id,
        ))
        batch = conn.execute("""
            SELECT *
            FROM gift_subscription_batches
            WHERE id = ?
        """, (batch_id,)).fetchone()

    return {
        **_gift_batch_summary(batch),
        "assigned_user_ids": assigned_user_ids,
        "expires_at": expires_at,
        "duplicate": False,
    }


def _streamer_for_room(conn, stream_id: int):
    row = conn.execute(
        "SELECT host_user_id FROM stream_rooms WHERE id = ?",
        (stream_id,),
    ).fetchone()
    return row["host_user_id"] if row is not None else None


def assign_pending_gift_subscription(
    stream_id: int,
    recipient_user_id: int,
):
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        room = conn.execute("""
            SELECT host_user_id
            FROM stream_rooms
            WHERE id = ? AND status = 'live'
        """, (stream_id,)).fetchone()
        if room is None:
            raise GiftSubscriptionStreamEnded
        streamer_user_id = room["host_user_id"]

        if recipient_user_id == streamer_user_id:
            return None
        already_subscribed = conn.execute("""
            SELECT 1
            FROM channel_subscriptions
            WHERE subscriber_user_id = ?
              AND streamer_user_id = ?
              AND status = 'active'
              AND (expires_at IS NULL OR expires_at > ?)
        """, (
            recipient_user_id,
            streamer_user_id,
            int(time.time()),
        )).fetchone()
        if already_subscribed is not None:
            return None

        unit = conn.execute("""
            SELECT units.id, units.batch_id, batches.sender_user_id
            FROM gift_subscription_units AS units
            JOIN gift_subscription_batches AS batches
              ON batches.id = units.batch_id
            WHERE units.streamer_user_id = ?
              AND units.status = 'pending'
              AND batches.sender_user_id != ?
            ORDER BY units.id
            LIMIT 1
        """, (streamer_user_id, recipient_user_id)).fetchone()
        if unit is None:
            return None

        assigned_at = int(time.time())
        expires_at = add_calendar_month(assigned_at)
        cursor = conn.execute("""
            INSERT INTO channel_subscriptions (
                subscriber_user_id, streamer_user_id, status, source,
                gift_sender_user_id, created_at, expires_at, paid_price
            )
            VALUES (?, ?, 'active', 'gift', ?, ?, ?, 0)
            ON CONFLICT(subscriber_user_id, streamer_user_id) DO UPDATE
            SET status = 'active',
                source = 'gift',
                gift_sender_user_id = excluded.gift_sender_user_id,
                created_at = excluded.created_at,
                expires_at = excluded.expires_at,
                paid_price = 0
            WHERE channel_subscriptions.expires_at IS NOT NULL
              AND channel_subscriptions.expires_at <= ?
        """, (
            recipient_user_id,
            streamer_user_id,
            unit["sender_user_id"],
            assigned_at,
            expires_at,
            assigned_at,
        ))
        if cursor.rowcount == 0:
            return None

        updated_unit = conn.execute("""
            UPDATE gift_subscription_units
            SET status = 'assigned',
                recipient_user_id = ?,
                assigned_at = ?
            WHERE id = ? AND status = 'pending'
        """, (recipient_user_id, assigned_at, unit["id"]))
        if updated_unit.rowcount == 0:
            raise RuntimeError("Pending gift unit was concurrently claimed")

        batch_update = conn.execute("""
            UPDATE gift_subscription_batches
            SET assigned_quantity = assigned_quantity + 1,
                pending_quantity = pending_quantity - 1
            WHERE id = ? AND pending_quantity > 0
        """, (unit["batch_id"],))
        if batch_update.rowcount == 0:
            raise RuntimeError("Pending gift batch has no remaining units")
        batch = conn.execute("""
            SELECT requested_quantity, assigned_quantity,
                   pending_quantity, assigned_immediately
            FROM gift_subscription_batches
            WHERE id = ?
        """, (unit["batch_id"],)).fetchone()

    return {
        "batch_id": unit["batch_id"],
        "sender_user_id": unit["sender_user_id"],
        "recipient_user_id": recipient_user_id,
        "streamer_user_id": streamer_user_id,
        "assigned_at": assigned_at,
        "total_gifted": batch["requested_quantity"],
        "assigned_total": batch["assigned_quantity"],
        "assigned_immediately": batch["assigned_immediately"],
        "pending_gifts": batch["pending_quantity"],
        "expires_at": expires_at,
    }


async def list_livekit_participant_user_ids(room_name: str):
    server_url = os.getenv("LIVEKIT_URL")
    api_key = os.getenv("LIVEKIT_API_KEY")
    api_secret = os.getenv("LIVEKIT_API_SECRET")
    if not server_url or not api_key or not api_secret:
        raise HTTPException(503, "LiveKit 尚未完成伺服器端設定")

    livekit_api = api.LiveKitAPI(server_url, api_key, api_secret)
    try:
        response = await livekit_api.room.list_participants(
            api.ListParticipantsRequest(room=room_name)
        )
    finally:
        await livekit_api.aclose()

    return {
        int(participant.identity)
        for participant in response.participants
        if participant.identity.isdecimal()
    }


async def publish_viewer_count(stream_id: int, viewer_count: int):
    if connection_manager.viewer_counts.get(stream_id) == viewer_count:
        return
    connection_manager.viewer_counts[stream_id] = viewer_count
    await connection_manager.broadcast(stream_id, {
        "type": "viewer.count",
        "data": {
            "stream_id": stream_id,
            "viewer_count": viewer_count,
        },
    })


async def publish_subscription_update(
    streamer_user_id: int,
    subscriber_user_id: int,
    source: str,
    stream_id: int | None,
    expires_at: int | None = None,
):
    event = {
        "type": "subscription.updated",
        "data": {
            "streamer_id": streamer_user_id,
            "subscriber_id": subscriber_user_id,
            "is_subscribed": True,
            "source": source,
            "expires_at": expires_at,
        },
    }
    await connection_manager.broadcast_user(subscriber_user_id, event)
    await connection_manager.broadcast_user(streamer_user_id, event)
    if stream_id is not None:
        await connection_manager.broadcast(stream_id, event)


def current_user(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(401, "尚未登入")

    user = get_session_user(token)
    if user is None:
        raise HTTPException(
            401, "登入已失效，請重新登入"
        )

    return user


class ConnectionManager:
    def __init__(self):
        self.connections: dict[int, set[WebSocket]] = defaultdict(set)
        self.stream_by_connection: dict[WebSocket, int] = {}
        self.session_by_connection: dict[WebSocket, str] = {}
        self.user_by_connection: dict[WebSocket, int] = {}
        self.message_times: dict[int, deque[float]] = {}
        self.gift_times: dict[int, deque[float]] = {}
        self.viewer_counts: dict[int, int] = {}

    async def connect(
        self,
        stream_id: int,
        websocket: WebSocket,
        session_hash: str,
        user_id: int,
    ):
        await websocket.accept()
        self.connections[stream_id].add(websocket)
        self.stream_by_connection[websocket] = stream_id
        self.session_by_connection[websocket] = session_hash
        self.user_by_connection[websocket] = user_id

    async def disconnect(self, websocket: WebSocket):
        stream_id = self.stream_by_connection.pop(websocket, None)
        self.session_by_connection.pop(websocket, None)
        self.user_by_connection.pop(websocket, None)

        if stream_id is not None:
            stream_connections = self.connections.get(stream_id)
            if stream_connections is not None:
                stream_connections.discard(websocket)
                if not stream_connections:
                    self.connections.pop(stream_id, None)

    async def broadcast(self, stream_id: int, event: dict):
        for websocket in tuple(self.connections.get(stream_id, ())):
            try:
                await websocket.send_json(event)
            except (OSError, RuntimeError, WebSocketDisconnect):
                await self.disconnect(websocket)

    async def broadcast_user(self, user_id: int, event: dict):
        for websocket, connected_user_id in tuple(
            self.user_by_connection.items()
        ):
            if connected_user_id != user_id:
                continue
            try:
                await websocket.send_json(event)
            except (OSError, RuntimeError, WebSocketDisconnect):
                await self.disconnect(websocket)

    def allow_message(self, user_id: int):
        now = time.monotonic()
        timestamps = self.message_times.setdefault(user_id, deque())
        while timestamps and now - timestamps[0] >= 10:
            timestamps.popleft()

        if timestamps and now - timestamps[-1] < 1:
            return False
        if len(timestamps) >= 5:
            return False

        timestamps.append(now)
        return True

    def allow_gift(self, user_id: int):
        now = time.monotonic()
        timestamps = self.gift_times.setdefault(user_id, deque())
        while timestamps and now - timestamps[0] >= 10:
            timestamps.popleft()

        if timestamps and now - timestamps[-1] < 0.5:
            return False
        if len(timestamps) >= 10:
            return False

        timestamps.append(now)
        return True

    async def disconnect_session(self, session_hash: str):
        sockets = [
            websocket
            for websocket, connected_session in self.session_by_connection.items()
            if connected_session == session_hash
        ]
        for websocket in sockets:
            try:
                await websocket.close(
                    code=4401,
                    reason="Session ended"
                )
            except (OSError, RuntimeError, WebSocketDisconnect):
                logger.debug("WebSocket already disconnected during logout")
            await self.disconnect(websocket)

    async def close_stream(self, stream_id: int):
        await self.broadcast(stream_id, {
            "type": "stream.ended",
            "stream_id": stream_id,
        })
        self.viewer_counts.pop(stream_id, None)
        for websocket in tuple(self.connections.get(stream_id, ())):
            try:
                await websocket.close(
                    code=4409,
                    reason="Stream ended"
                )
            except (OSError, RuntimeError, WebSocketDisconnect):
                logger.debug("WebSocket already disconnected while ending stream")
            await self.disconnect(websocket)


connection_manager = ConnectionManager()


def valid_websocket_origin(websocket: WebSocket):
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host")
    if not origin or not host:
        return False

    try:
        origin_url = urlsplit(origin)
    except ValueError:
        return False

    expected_scheme = {
        "ws": "http",
        "wss": "https",
    }.get(websocket.url.scheme, websocket.url.scheme)

    return (
        origin_url.scheme == expected_scheme
        and origin_url.netloc.lower() == host.lower()
        and origin_url.path in ("", "/")
        and not origin_url.query
        and not origin_url.fragment
        and origin_url.username is None
        and origin_url.password is None
    )


def room_is_live(stream_id: int):
    with get_connection() as conn:
        row = conn.execute(
            "SELECT status FROM stream_rooms WHERE id = ?",
            (stream_id,)
        ).fetchone()
    return row is not None and row["status"] == "live"


def create_chat_message(stream_id: int, user_id: int, content: str):
    created_at = int(time.time())
    with get_connection() as conn:
        cursor = conn.execute("""
            INSERT INTO messages (stream_id, user_id, content, created_at)
            SELECT ?, ?, ?, ?
            WHERE EXISTS (
                SELECT 1 FROM stream_rooms
                WHERE id = ? AND status = 'live'
            )
        """, (
            stream_id,
            user_id,
            content,
            created_at,
            stream_id,
        ))
        if cursor.rowcount == 0:
            return None
        message_id = cursor.lastrowid
        row = conn.execute("""
            SELECT m.id, m.stream_id, m.user_id, u.username,
                   u.avatar_filename, m.content, m.created_at,
                   CASE WHEN s.subscriber_user_id IS NULL THEN 0 ELSE 1 END
                       AS is_subscriber,
                   s.expires_at AS subscription_expires_at
            FROM messages AS m
            JOIN users AS u ON u.id = m.user_id
            JOIN stream_rooms AS r ON r.id = m.stream_id
            LEFT JOIN channel_subscriptions AS s
              ON s.subscriber_user_id = m.user_id
             AND s.streamer_user_id = r.host_user_id
             AND s.status = 'active'
             AND (s.expires_at IS NULL OR s.expires_at > ?)
            WHERE m.id = ?
        """, (created_at, message_id)).fetchone()

    return {
        "id": row["id"],
        "stream_id": row["stream_id"],
        "user_id": row["user_id"],
        "username": row["username"],
        "avatar_url": user_avatar_url(row["user_id"], row["avatar_filename"]),
        "content": row["content"],
        "created_at": row["created_at"],
        "is_subscriber": bool(row["is_subscriber"]),
        "subscription_expires_at": row["subscription_expires_at"],
    }


class WalletOperationError(Exception):
    pass


class WalletIdempotencyConflict(WalletOperationError):
    pass


class WalletNotFound(WalletOperationError):
    pass


class WalletLimitExceeded(WalletOperationError):
    pass


class SubscriptionIdempotencyConflict(WalletOperationError):
    pass


class SubscriptionStreamerNotFound(WalletOperationError):
    pass


def get_wallet_balance(user_id: int) -> int:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT balance FROM wallets WHERE user_id = ?",
            (user_id,)
        ).fetchone()
    if row is None:
        raise WalletNotFound("Wallet is not initialized")
    return int(row["balance"])


def apply_wallet_topup(
    user_id: int,
    amount: int,
    request_id: str,
) -> dict:
    idempotency_key = f"topup:{request_id}"
    now = int(time.time())
    created_at = datetime.now(timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("""
            SELECT transaction_id, transaction_type, amount
            FROM wallet_transactions
            WHERE user_id = ? AND idempotency_key = ?
        """, (user_id, idempotency_key)).fetchone()
        if existing is not None:
            if (
                existing["transaction_type"] != "topup"
                or existing["amount"] != amount
            ):
                raise WalletIdempotencyConflict(
                    "This request ID was already used for a different top-up"
                )
            balance_row = conn.execute(
                "SELECT balance FROM wallets WHERE user_id = ?",
                (user_id,)
            ).fetchone()
            if balance_row is None:
                raise WalletNotFound("Wallet is not initialized")
            return {
                "transaction_id": existing["transaction_id"],
                "balance": int(balance_row["balance"]),
                "duplicate": True,
            }

        updated = conn.execute("""
            UPDATE wallets
            SET balance = balance + ?, updated_at = ?
            WHERE user_id = ? AND balance <= ?
        """, (
            amount,
            now,
            user_id,
            MAX_WALLET_BALANCE - amount,
        ))
        if updated.rowcount != 1:
            balance_row = conn.execute(
                "SELECT balance FROM wallets WHERE user_id = ?",
                (user_id,)
            ).fetchone()
            if balance_row is None:
                raise WalletNotFound("Wallet is not initialized")
            raise WalletLimitExceeded("Wallet balance limit exceeded")

        balance = int(conn.execute(
            "SELECT balance FROM wallets WHERE user_id = ?",
            (user_id,)
        ).fetchone()["balance"])
        transaction = conn.execute("""
            INSERT INTO wallet_transactions
                (user_id, transaction_type, amount, balance_after,
                 idempotency_key, created_at)
            VALUES (?, 'topup', ?, ?, ?, ?)
        """, (
            user_id,
            amount,
            balance,
            idempotency_key,
            created_at,
        ))

    return {
        "transaction_id": transaction.lastrowid,
        "balance": balance,
        "duplicate": False,
    }


def apply_monthly_subscription(
    subscriber_user_id: int,
    streamer_user_id: int,
    request_id: str,
) -> dict:
    idempotency_key = f"subscription:{request_id}"
    now = int(time.time())
    created_at = datetime.now(timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = conn.execute("""
            SELECT transaction_id, transaction_type, amount, balance_after,
                   related_streamer_user_id, subscription_expires_at
            FROM wallet_transactions
            WHERE user_id = ? AND idempotency_key = ?
        """, (subscriber_user_id, idempotency_key)).fetchone()
        if previous is not None:
            if (
                previous["transaction_type"] != "subscription"
                or previous["related_streamer_user_id"] != streamer_user_id
            ):
                raise SubscriptionIdempotencyConflict
            current_wallet = conn.execute("""
                SELECT balance
                FROM wallets
                WHERE user_id = ?
            """, (subscriber_user_id,)).fetchone()
            if current_wallet is None:
                raise WalletNotFound("Wallet is not initialized")
            return {
                "transaction_id": previous["transaction_id"],
                "streamer_id": streamer_user_id,
                "price": -previous["amount"],
                "balance": current_wallet["balance"],
                "expires_at": previous["subscription_expires_at"],
                "is_subscribed": True,
                "source": "self",
                "created": False,
                "duplicate": True,
            }

        streamer = conn.execute("""
            SELECT subscription_price
            FROM users
            WHERE id = ?
        """, (streamer_user_id,)).fetchone()
        if streamer is None:
            raise SubscriptionStreamerNotFound

        wallet = conn.execute("""
            SELECT balance
            FROM wallets
            WHERE user_id = ?
        """, (subscriber_user_id,)).fetchone()
        if wallet is None:
            raise WalletNotFound("Wallet is not initialized")

        current_subscription = conn.execute("""
            SELECT source, paid_price, expires_at
            FROM channel_subscriptions
            WHERE subscriber_user_id = ?
              AND streamer_user_id = ?
              AND status = 'active'
              AND (expires_at IS NULL OR expires_at > ?)
        """, (subscriber_user_id, streamer_user_id, now)).fetchone()
        if current_subscription is not None:
            return {
                "streamer_id": streamer_user_id,
                "price": current_subscription["paid_price"],
                "balance": int(wallet["balance"]),
                "expires_at": current_subscription["expires_at"],
                "is_subscribed": True,
                "source": current_subscription["source"],
                "created": False,
                "duplicate": False,
            }

        price = int(streamer["subscription_price"])
        if int(wallet["balance"]) < price:
            return {
                "status": "insufficient",
                "price": price,
                "balance": int(wallet["balance"]),
                "is_subscribed": False,
                "created": False,
                "duplicate": False,
            }

        expires_at = add_calendar_month(now)
        new_balance = int(wallet["balance"]) - price
        wallet_update = conn.execute("""
            UPDATE wallets
            SET balance = ?, updated_at = ?
            WHERE user_id = ? AND balance >= ?
        """, (new_balance, now, subscriber_user_id, price))
        if wallet_update.rowcount != 1:
            raise RuntimeError("Wallet balance changed during subscription")

        subscription = conn.execute("""
            INSERT INTO channel_subscriptions (
                subscriber_user_id, streamer_user_id, status, source,
                gift_sender_user_id, created_at, expires_at, paid_price
            )
            VALUES (?, ?, 'active', 'self', NULL, ?, ?, ?)
            ON CONFLICT(subscriber_user_id, streamer_user_id) DO UPDATE
            SET status = 'active',
                source = 'self',
                gift_sender_user_id = NULL,
                created_at = excluded.created_at,
                expires_at = excluded.expires_at,
                paid_price = excluded.paid_price
            WHERE channel_subscriptions.expires_at IS NOT NULL
              AND channel_subscriptions.expires_at <= ?
        """, (
            subscriber_user_id,
            streamer_user_id,
            now,
            expires_at,
            price,
            now,
        ))
        if subscription.rowcount != 1:
            raise RuntimeError("Active subscription changed during purchase")

        transaction = conn.execute("""
            INSERT INTO wallet_transactions (
                user_id, transaction_type, amount, balance_after,
                idempotency_key, related_streamer_user_id,
                subscription_expires_at, created_at
            )
            VALUES (?, 'subscription', ?, ?, ?, ?, ?, ?)
        """, (
            subscriber_user_id,
            -price,
            new_balance,
            idempotency_key,
            streamer_user_id,
            expires_at,
            created_at,
        ))

    return {
        "transaction_id": transaction.lastrowid,
        "streamer_id": streamer_user_id,
        "price": price,
        "balance": new_balance,
        "expires_at": expires_at,
        "is_subscribed": True,
        "source": "self",
        "created": True,
        "duplicate": False,
    }


def apply_gift_transaction(
    stream_id: int,
    user_id: int,
    gift_id: int,
    request_id: str | None,
) -> dict:
    gift = GIFTS_BY_ID[gift_id]
    event_id = str(uuid4())
    created_at = datetime.now(timezone.utc).isoformat(
        timespec="milliseconds"
    ).replace("+00:00", "Z")
    idempotency_key = (
        f"gift:{stream_id}:{request_id or event_id}"
    )

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        room = conn.execute(
            "SELECT status FROM stream_rooms WHERE id = ?",
            (stream_id,)
        ).fetchone()
        if room is None or room["status"] != "live":
            return {"status": "ended"}

        if request_id is not None:
            existing = conn.execute("""
                SELECT event_id FROM gift_events
                WHERE stream_id = ? AND sender_id = ? AND request_id = ?
            """, (stream_id, user_id, request_id)).fetchone()
            if existing is not None:
                balance_row = conn.execute(
                    "SELECT balance FROM wallets WHERE user_id = ?",
                    (user_id,)
                ).fetchone()
                if balance_row is None:
                    raise WalletNotFound("Wallet is not initialized")
                return {
                    "status": "duplicate",
                    "event_id": existing["event_id"],
                    "balance": int(balance_row["balance"]),
                }

        updated = conn.execute("""
            UPDATE wallets
            SET balance = balance - ?, updated_at = ?
            WHERE user_id = ? AND balance >= ?
        """, (gift.display_price, int(time.time()), user_id, gift.display_price))
        if updated.rowcount != 1:
            balance_row = conn.execute(
                "SELECT balance FROM wallets WHERE user_id = ?",
                (user_id,)
            ).fetchone()
            if balance_row is None:
                raise WalletNotFound("Wallet is not initialized")
            return {
                "status": "insufficient",
                "balance": int(balance_row["balance"]),
            }

        conn.execute("""
            INSERT INTO gift_events
                (event_id, stream_id, sender_id, gift_id, request_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (event_id, stream_id, user_id, gift_id, request_id, created_at))
        balance = int(conn.execute(
            "SELECT balance FROM wallets WHERE user_id = ?",
            (user_id,)
        ).fetchone()["balance"])
        conn.execute("""
            INSERT INTO wallet_transactions
                (user_id, transaction_type, amount, balance_after,
                 idempotency_key, related_gift_event_id, created_at)
            VALUES (?, 'gift', ?, ?, ?, ?, ?)
        """, (
            user_id,
            -gift.display_price,
            balance,
            idempotency_key,
            event_id,
            created_at,
        ))

    return {
        "status": "success",
        "balance": balance,
        "event": {
            "event_id": event_id,
            "stream_id": stream_id,
            "sender_id": user_id,
            "gift_id": gift_id,
            "gift_name": gift.name,
            "gift_icon": gift.icon,
            "created_at": created_at,
        },
    }


def get_stream_leaderboard(stream_id: int) -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT u.id AS user_id, u.username,
                   SUM(-t.amount) AS total_coins
            FROM wallet_transactions AS t
            JOIN gift_events AS g
              ON g.event_id = t.related_gift_event_id
            JOIN users AS u ON u.id = t.user_id
            WHERE t.transaction_type = 'gift' AND g.stream_id = ?
            GROUP BY u.id, u.username
            ORDER BY total_coins DESC, u.username COLLATE NOCASE ASC, u.id ASC
            LIMIT 5
        """, (stream_id,)).fetchall()
    return [{
        "rank": rank,
        "user_id": row["user_id"],
        "username": row["username"],
        "total_coins": int(row["total_coins"]),
    } for rank, row in enumerate(rows, start=1)]


def gift_request_exists(stream_id: int, user_id: int, request_id: str):
    with get_connection() as conn:
        row = conn.execute("""
            SELECT 1 FROM gift_events
            WHERE stream_id = ? AND sender_id = ? AND request_id = ?
        """, (stream_id, user_id, request_id)).fetchone()
    return row is not None


# ========== Website routes ==========

@app.get("/")
def home():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/stream/{room_id}")
def stream_page(room_id: int):
    return FileResponse(FRONTEND_DIR / "stream.html")




@app.get("/login")
def login_page():
    return FileResponse(FRONTEND_DIR / "login.html")


@app.get("/register")
def register_page():
    return FileResponse(FRONTEND_DIR / "register.html")


@app.get("/profile")
def profile_page():
    return FileResponse(FRONTEND_DIR / "profile.html")


# Redirect the old /auth route to /login
@app.get("/auth")
def auth_page():
    return RedirectResponse(url="/login", status_code=302)


@app.get("/api/status")
def api_status():
    return {
        "status": "running",
        "message": "FastAPI backend is working"
    }


@app.get("/api/gifts")
def list_gifts(_=Depends(current_user)):
    return [{
        "id": gift.id,
        "name": gift.name,
        "icon": gift.icon,
        "display_price": gift.display_price,
    } for gift in GIFT_CATALOG]


@app.get("/api/wallet/balance")
def wallet_balance_api(user=Depends(current_user)):
    try:
        balance = get_wallet_balance(user["id"])
    except WalletNotFound as error:
        logger.error("Missing wallet for user_id=%s", user["id"])
        raise HTTPException(500, "Wallet is not initialized") from error
    return {"balance": balance}


@app.post("/api/wallet/topups")
async def wallet_topup_api(
    data: WalletTopupRequest,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    try:
        result = await asyncio.to_thread(
            apply_wallet_topup,
            user["id"],
            data.amount,
            str(data.request_id),
        )
    except WalletIdempotencyConflict as error:
        raise HTTPException(409, str(error)) from error
    except WalletNotFound as error:
        logger.error("Missing wallet for user_id=%s", user["id"])
        raise HTTPException(500, "Wallet is not initialized") from error
    except WalletLimitExceeded as error:
        raise HTTPException(409, "Wallet balance limit exceeded") from error

    await connection_manager.broadcast_user(user["id"], {
        "type": "wallet.balance",
        "data": {"balance": result["balance"]},
    })
    return result


# ========== Register ==========

@app.post("/api/auth/register", status_code=201)
def register(
    data: Credentials,
    _=Depends(require_ajax)
):
    username = data.username.strip().lower()

    if not re.fullmatch(r"[a-z0-9_]{3,24}", username):
        raise HTTPException(
            400, "帳號限 3～24 位英文、數字或底線"
        )

    if not 8 <= len(data.password) <= 128:
        raise HTTPException(
            400, "密碼長度需在 8～128 字元之間"
        )

    hashed = password_hasher.hash(data.password)

    try:
        with get_connection() as conn:
            cursor = conn.execute(
                """INSERT INTO users
                   (username, password_hash)
                   VALUES (?, ?)""",
                (username, hashed)
            )
            user_id = cursor.lastrowid
            now = int(time.time())
            conn.execute("""
                INSERT INTO wallets
                    (user_id, balance, created_at, updated_at)
                VALUES (?, ?, ?, ?)
            """, (user_id, INITIAL_WALLET_BALANCE, now, now))

    except sqlite3.IntegrityError:
        raise HTTPException(
            409, "此帳號已有人使用"
        )

    return {
        "id": user_id,
        "username": username,
        "message": "註冊成功，請登入"
    }


# ========== Login ==========

@app.post("/api/auth/login")
def login(
    data: Credentials,
    response: Response,
    _=Depends(require_ajax)
):
    username = data.username.strip().lower()

    with get_connection() as conn:
        row = conn.execute(
            """SELECT id, username, password_hash
               FROM users WHERE username = ?""",
            (username,)
        ).fetchone()

    if row is None or not password_hasher.verify(
        data.password, row["password_hash"]
    ):
        raise HTTPException(
            401, "帳號或密碼錯誤"
        )

    token = secrets.token_urlsafe(32)

    with get_connection() as conn:
        conn.execute(
            "DELETE FROM sessions WHERE expires_at <= ?",
            (int(time.time()),)
        )

        conn.execute(
            """INSERT INTO sessions
               (token_hash, user_id, expires_at)
               VALUES (?, ?, ?)""",
            (
                token_digest(token),
                row["id"],
                int(time.time()) + SESSION_TTL
            )
        )

    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_TTL,
        httponly=True,
        samesite="lax",
        secure=os.getenv("COOKIE_SECURE") == "1",
        path="/"
    )

    return {
        "message": "登入成功",
        "username": row["username"]
    }


# ========== Check login status ==========

@app.get("/api/auth/me")
def me(user=Depends(current_user)):
    return user


@app.get("/api/profile")
def get_profile(user=Depends(current_user)):
    with get_connection() as conn:
        row = conn.execute("""
            SELECT username, subscription_price, avatar_filename
            FROM users
            WHERE id = ?
        """, (user["id"],)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到會員資料")
    return {
        "username": row["username"],
        "subscription_price": row["subscription_price"],
        "avatar_url": user_avatar_url(user["id"], row["avatar_filename"]),
    }


@app.patch("/api/profile")
def update_profile(
    data: ProfileUpdate,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    username = data.username.strip().lower()
    if not re.fullmatch(r"[a-z0-9_]{3,24}", username):
        raise HTTPException(400, "帳號限 3～24 位英文、數字或底線")

    try:
        with get_connection() as conn:
            conn.execute("""
                UPDATE users
                SET username = ?, subscription_price = ?
                WHERE id = ?
            """, (username, data.subscription_price, user["id"]))
            row = conn.execute("""
                SELECT username, subscription_price, avatar_filename
                FROM users
                WHERE id = ?
            """, (user["id"],)).fetchone()
    except sqlite3.IntegrityError as error:
        raise HTTPException(409, "此帳號已有人使用") from error

    return {
        "username": row["username"],
        "subscription_price": row["subscription_price"],
        "avatar_url": user_avatar_url(user["id"], row["avatar_filename"]),
    }


@app.get("/api/users/{user_id}/avatar/{filename}")
def get_user_avatar(user_id: int, filename: str):
    if not re.fullmatch(r"[a-f0-9]{32}\.webp", filename):
        raise HTTPException(404, "找不到頭像")
    with get_connection() as conn:
        row = conn.execute(
            "SELECT avatar_filename FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if row is None or row["avatar_filename"] != filename:
        raise HTTPException(404, "找不到頭像")

    avatar_path = DB_DIR / "avatars" / filename
    if not avatar_path.is_file():
        raise HTTPException(404, "找不到頭像")
    return FileResponse(
        avatar_path,
        media_type="image/webp",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.post("/api/profile/avatar")
async def upload_profile_avatar(
    image: UploadFile = File(...),
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    try:
        image_bytes = await image.read(MAX_AVATAR_UPLOAD_BYTES + 1)
    finally:
        await image.close()
    if len(image_bytes) > MAX_AVATAR_UPLOAD_BYTES:
        raise HTTPException(413, "頭像檔案不可超過 2 MB")
    if not image_bytes:
        raise HTTPException(400, "請選擇圖片檔案")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(image_bytes)) as uploaded:
                if uploaded.format not in {"JPEG", "PNG", "WEBP"}:
                    raise HTTPException(400, "頭像僅支援 JPEG、PNG 或 WebP")
                width, height = uploaded.size
                if (
                    width > MAX_AVATAR_DIMENSION
                    or height > MAX_AVATAR_DIMENSION
                    or width * height > MAX_AVATAR_PIXELS
                ):
                    raise HTTPException(400, "圖片尺寸過大")
                uploaded.verify()
            with Image.open(BytesIO(image_bytes)) as decoded:
                decoded.load()
                avatar = ImageOps.fit(
                    decoded.convert("RGB"),
                    (256, 256),
                    method=Image.Resampling.LANCZOS,
                )
                output = BytesIO()
                avatar.save(output, format="WEBP", quality=85, method=6)
                normalized_image = output.getvalue()
    except HTTPException:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
    ) as error:
        raise HTTPException(400, "無法讀取圖片，請重新選擇有效圖片") from error

    avatar_dir = DB_DIR / "avatars"
    avatar_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid4().hex}.webp"
    avatar_path = avatar_dir / filename
    temporary_path = avatar_dir / f".{uuid4().hex}.tmp"
    temporary_path.write_bytes(normalized_image)
    temporary_path.replace(avatar_path)

    try:
        with get_connection() as conn:
            previous = conn.execute(
                "SELECT avatar_filename FROM users WHERE id = ?",
                (user["id"],),
            ).fetchone()
            if previous is None:
                raise HTTPException(404, "找不到會員資料")
            conn.execute(
                "UPDATE users SET avatar_filename = ? WHERE id = ?",
                (filename, user["id"]),
            )
    except sqlite3.Error:
        if avatar_path.exists():
            avatar_path.unlink()
        raise

    old_filename = previous["avatar_filename"]
    if old_filename and old_filename != filename:
        old_path = avatar_dir / old_filename
        try:
            old_path.unlink(missing_ok=True)
        except OSError as error:
            logger.warning("Could not remove previous avatar: %s", error)

    return {
        "avatar_url": user_avatar_url(user["id"], filename),
    }


# ========== Logout ==========

@app.post("/api/auth/logout")
async def logout(
    request: Request,
    response: Response,
    _=Depends(require_ajax)
):
    token = request.cookies.get(SESSION_COOKIE)

    if token:
        session_hash = token_digest(token)
        with get_connection() as conn:
            conn.execute(
                """DELETE FROM sessions
                   WHERE token_hash = ?""",
                (session_hash,)
            )
        await connection_manager.disconnect_session(session_hash)

    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/"
    )

    return {"message": "已登出"}


# ========== Stream rooms ==========

@app.post("/api/rooms", status_code=201)
def create_stream_room(
    data: StreamRoomCreate,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    title = data.title.strip()
    description = data.description.strip()

    if not 1 <= len(title) <= 100:
        raise HTTPException(
            400,
            "直播標題長度需為 1～100 字"
        )
    if len(description) > 500:
        raise HTTPException(400, "直播描述不可超過 500 字")

    room_name = f"capstone-{uuid4().hex}"
    now = int(time.time())

    with get_connection() as conn:
        cursor = conn.execute(
            """INSERT INTO stream_rooms
               (livekit_room_name, title, description, updated_at,
                host_user_id, status, created_at)
               VALUES (?, ?, ?, ?, ?, 'created', ?)""",
            (room_name, title, description, now, user["id"], now)
        )
        room_id = cursor.lastrowid

    return {
        "id": room_id,
        "title": title,
        "description": description,
        "host_user_id": user["id"],
        "status": "created",
    }


@app.get("/api/rooms/{room_id}")
def stream_room_details(
    room_id: int,
    user=Depends(current_user),
):
    with get_connection() as conn:
        row = conn.execute("""
            SELECT r.id, r.title, r.description, r.updated_at,
                   r.host_user_id, u.username AS host_username,
                   u.avatar_filename, u.subscription_price,
                   r.status, r.created_at, r.started_at
            FROM stream_rooms AS r
            JOIN users AS u ON u.id = r.host_user_id
            WHERE r.id = ?
        """, (room_id,)).fetchone()

    if row is None:
        raise HTTPException(404, "找不到直播間")

    is_host = row["host_user_id"] == user["id"]
    if row["status"] == "ended":
        raise HTTPException(409, "直播間已結束")
    if not is_host and row["status"] != "live":
        raise HTTPException(409, "直播尚未開始")
    subscription = get_active_channel_subscription(
        user["id"],
        row["host_user_id"],
    )

    return {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        "updated_at": row["updated_at"],
        "host_user_id": row["host_user_id"],
        "host_username": row["host_username"],
        "host_avatar_url": user_avatar_url(
            row["host_user_id"],
            row["avatar_filename"],
        ),
        "subscription_price": row["subscription_price"],
        "status": row["status"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "role": "host" if is_host else "viewer",
        "is_subscribed": subscription is not None,
        "subscription_expires_at": (
            subscription["expires_at"] if subscription else None
        ),
        "server_now": int(time.time()),
        "max_gift_subscriptions_per_request": MAX_GIFT_SUBS_PER_REQUEST,
    }


@app.patch("/api/rooms/{room_id}")
async def update_stream_room(
    room_id: int,
    data: StreamRoomUpdate,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    title = data.title.strip()
    description = data.description.strip()
    if not 1 <= len(title) <= 100:
        raise HTTPException(400, "直播標題長度需為 1～100 字")
    if len(description) > 500:
        raise HTTPException(400, "直播描述不可超過 500 字")

    now = int(time.time())
    with get_connection() as conn:
        room = conn.execute("""
            SELECT host_user_id, status
            FROM stream_rooms
            WHERE id = ?
        """, (room_id,)).fetchone()
        if room is None:
            raise HTTPException(404, "找不到直播間")
        if room["host_user_id"] != user["id"]:
            raise HTTPException(403, "只有主播可以編輯直播資訊")
        if room["status"] == "ended":
            raise HTTPException(409, "直播間已結束")
        conn.execute("""
            UPDATE stream_rooms
            SET title = ?, description = ?, updated_at = ?
            WHERE id = ? AND status != 'ended'
        """, (title, description, now, room_id))

    event = {
        "type": "stream.updated",
        "data": {
            "stream_id": room_id,
            "title": title,
            "description": description,
            "updated_at": now,
        },
    }
    if room["status"] == "live":
        await connection_manager.broadcast(room_id, event)
    return event["data"]


@app.post("/api/streamers/{streamer_user_id}/subscribe")
async def subscribe_to_streamer(
    streamer_user_id: int,
    data: SubscriptionPurchaseRequest,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    if streamer_user_id == user["id"]:
        raise HTTPException(409, "不能訂閱自己的頻道")

    try:
        result = await asyncio.to_thread(
            apply_monthly_subscription,
            user["id"],
            streamer_user_id,
            str(data.request_id),
        )
    except SubscriptionIdempotencyConflict as error:
        raise HTTPException(
            409,
            "此訂閱請求 ID 已用於不同的主播",
        ) from error
    except SubscriptionStreamerNotFound as error:
        raise HTTPException(404, "找不到主播") from error
    except WalletNotFound as error:
        logger.error("Missing wallet for user_id=%s", user["id"])
        raise HTTPException(500, "Wallet is not initialized") from error

    if result.get("status") == "insufficient":
        raise HTTPException(
            409,
            f"Coins 不足；月費為 {result['price']} Coins",
        )

    if result["created"]:
        with get_connection() as conn:
            live_stream_ids = [
                row["id"]
                for row in conn.execute("""
                SELECT id
                FROM stream_rooms
                WHERE host_user_id = ? AND status = 'live'
                """, (streamer_user_id,)).fetchall()
            ]
        for stream_id in live_stream_ids:
            await publish_subscription_update(
                streamer_user_id,
                user["id"],
                result["source"],
                stream_id,
                result["expires_at"],
            )
        await connection_manager.broadcast_user(user["id"], {
            "type": "wallet.balance",
            "data": {"balance": result["balance"]},
        })

    return result


@app.get("/api/rooms/{room_id}/presence")
async def stream_presence(
    room_id: int,
    user=Depends(current_user),
):
    room = get_stream_room(room_id)
    if room["status"] != "live":
        raise HTTPException(409, "直播尚未開始或已結束")

    participant_user_ids = await list_livekit_participant_user_ids(
        room["livekit_room_name"]
    )
    viewer_count = len(participant_user_ids - {room["host_user_id"]})
    await publish_viewer_count(room_id, viewer_count)
    subscription = get_active_channel_subscription(
        user["id"],
        room["host_user_id"],
    )
    return {
        "stream_id": room_id,
        "viewer_count": viewer_count,
        "is_subscribed": subscription is not None,
        "subscription_expires_at": (
            subscription["expires_at"] if subscription else None
        ),
        "server_now": int(time.time()),
    }


@app.post("/api/rooms/{room_id}/presence")
async def confirm_stream_presence(
    room_id: int,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    room = get_stream_room(room_id)
    if room["status"] != "live":
        raise HTTPException(409, "直播尚未開始或已結束")

    participant_user_ids = await list_livekit_participant_user_ids(
        room["livekit_room_name"]
    )
    if (
        user["id"] != room["host_user_id"]
        and user["id"] not in participant_user_ids
    ):
        raise HTTPException(409, "請先連線至直播間再領取贈訂")

    assigned_gift = None
    if user["id"] != room["host_user_id"]:
        try:
            assigned_gift = await asyncio.to_thread(
                assign_pending_gift_subscription,
                room_id,
                user["id"],
            )
        except GiftSubscriptionStreamEnded as error:
            raise HTTPException(409, "直播已結束") from error

    viewer_count = len(participant_user_ids - {room["host_user_id"]})
    await publish_viewer_count(room_id, viewer_count)
    subscription = get_active_channel_subscription(
        user["id"], room["host_user_id"]
    )
    if assigned_gift is not None:
        await publish_subscription_update(
            room["host_user_id"],
            user["id"],
            "gift",
            room_id,
            assigned_gift["expires_at"],
        )
        await connection_manager.broadcast_user(
            assigned_gift["sender_user_id"],
            {
                "type": "gift_subscriptions.pending_assigned",
                "data": {
                    "batch_id": assigned_gift["batch_id"],
                    "total_gifted": assigned_gift["total_gifted"],
                    "assigned_total": assigned_gift["assigned_total"],
                    "assigned_immediately": assigned_gift[
                        "assigned_immediately"
                    ],
                    "pending_gifts": assigned_gift["pending_gifts"],
                    "sender_user_id": assigned_gift["sender_user_id"],
                    "streamer_id": room["host_user_id"],
                    "recipient_user_id": user["id"],
                },
            },
        )
    return {
        "stream_id": room_id,
        "viewer_count": viewer_count,
        "is_subscribed": subscription is not None,
        "subscription_expires_at": (
            subscription["expires_at"] if subscription else None
        ),
        "gift_assigned": assigned_gift is not None,
        "server_now": int(time.time()),
    }


@app.post("/api/rooms/{room_id}/gift-subscriptions")
async def gift_subscriptions(
    room_id: int,
    data: GiftSubscriptionRequest,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    room = get_stream_room(room_id)
    streamer_user_id = room["host_user_id"]
    if user["id"] == streamer_user_id:
        raise HTTPException(409, "主播不能贈送自己的頻道訂閱")

    request_id = str(data.request_id)
    try:
        previous = get_gift_subscription_batch(
            user["id"],
            streamer_user_id,
            request_id,
            data.quantity,
        )
    except GiftSubscriptionIdempotencyConflict as error:
        raise HTTPException(
            409,
            "此贈訂請求 ID 已用於不同的主播或數量",
        ) from error
    if previous is not None:
        return previous
    if room["status"] != "live":
        raise HTTPException(409, "直播尚未開始或已結束")

    participant_user_ids = await list_livekit_participant_user_ids(
        room["livekit_room_name"]
    )
    try:
        result = await asyncio.to_thread(
            create_gift_subscription_batch,
            room_id,
            user["id"],
            data.quantity,
            request_id,
            participant_user_ids,
        )
    except GiftSubscriptionIdempotencyConflict as error:
        raise HTTPException(
            409,
            "此贈訂請求 ID 已用於不同的主播或數量",
        ) from error
    except GiftSubscriptionStreamEnded as error:
        raise HTTPException(409, "直播已結束") from error

    if not result["duplicate"]:
        for recipient_user_id in result["assigned_user_ids"]:
            await publish_subscription_update(
                streamer_user_id,
                recipient_user_id,
                "gift",
                room_id,
                result["expires_at"],
            )
        summary = {
            key: value
            for key, value in result.items()
            if key not in ("assigned_user_ids", "duplicate")
        }
        event = {
            "type": "gift_subscriptions.completed",
            "data": {
                **summary,
                "streamer_id": streamer_user_id,
                "sender_user_id": user["id"],
            },
        }
        await connection_manager.broadcast_user(user["id"], event)
        await connection_manager.broadcast(room_id, event)

    return {
        key: value
        for key, value in result.items()
        if key not in ("assigned_user_ids", "duplicate")
    }


@app.get("/api/rooms")
def list_live_rooms(user=Depends(current_user)):
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT r.id, r.title, r.description, r.host_user_id,
                   u.username AS host_username, u.avatar_filename,
                   r.status, r.created_at
            FROM stream_rooms AS r
            JOIN users AS u ON u.id = r.host_user_id
            WHERE r.status = 'live'
            ORDER BY r.created_at DESC
        """).fetchall()

    return [{
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        "host_user_id": row["host_user_id"],
        "host_username": row["host_username"],
        "host_avatar_url": user_avatar_url(
            row["host_user_id"],
            row["avatar_filename"],
        ),
        "status": row["status"],
        "created_at": row["created_at"],
    } for row in rows]


@app.get("/api/rooms/{room_id}/messages")
def list_stream_messages(
    room_id: int,
    limit: int = Query(default=50, ge=1, le=100),
    user=Depends(current_user),
):
    room = get_stream_room(room_id)
    is_host = room["host_user_id"] == user["id"]
    if room["status"] == "ended":
        raise HTTPException(409, "直播間已結束")
    if not is_host and room["status"] != "live":
        raise HTTPException(409, "直播尚未開始")

    now = int(time.time())
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT m.id, m.stream_id, m.user_id, u.username,
                   u.avatar_filename, m.content, m.created_at,
                   CASE WHEN s.subscriber_user_id IS NULL THEN 0 ELSE 1 END
                       AS is_subscriber,
                   s.expires_at AS subscription_expires_at
            FROM messages AS m
            JOIN users AS u ON u.id = m.user_id
            LEFT JOIN channel_subscriptions AS s
              ON s.subscriber_user_id = m.user_id
             AND s.streamer_user_id = ?
             AND s.status = 'active'
             AND (s.expires_at IS NULL OR s.expires_at > ?)
            WHERE m.stream_id = ?
            ORDER BY m.id DESC
            LIMIT ?
        """, (room["host_user_id"], now, room_id, limit)).fetchall()

    return [{
        "id": row["id"],
        "stream_id": row["stream_id"],
        "user_id": row["user_id"],
        "username": row["username"],
        "avatar_url": user_avatar_url(
            row["user_id"],
            row["avatar_filename"],
        ),
        "content": row["content"],
        "created_at": row["created_at"],
        "is_subscriber": bool(row["is_subscriber"]),
        "subscription_expires_at": row["subscription_expires_at"],
    } for row in reversed(rows)]


@app.get("/api/rooms/{room_id}/leaderboard")
def stream_leaderboard_api(
    room_id: int,
    user=Depends(current_user),
):
    room = get_stream_room(room_id)
    is_host = room["host_user_id"] == user["id"]
    if room["status"] == "ended":
        raise HTTPException(409, "直播間已結束")
    if not is_host and room["status"] != "live":
        raise HTTPException(409, "直播尚未開始")
    return {
        "stream_id": room_id,
        "leaders": get_stream_leaderboard(room_id),
    }


@app.post("/api/rooms/{room_id}/start")
def start_stream_room(
    room_id: int,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    room = get_stream_room(room_id)

    if room["host_user_id"] != user["id"]:
        raise HTTPException(403, "只有主播可以開始直播")

    if room["status"] == "ended":
        raise HTTPException(409, "已結束的直播間不能重新開始")

    if room["status"] == "created":
        with get_connection() as conn:
            cursor = conn.execute("""
                UPDATE stream_rooms
                SET status = 'live', started_at = ?
                WHERE id = ? AND status = 'created'
            """, (int(time.time()), room_id))

            if cursor.rowcount == 0:
                updated_room = conn.execute(
                    "SELECT status FROM stream_rooms WHERE id = ?",
                    (room_id,)
                ).fetchone()
                if updated_room is None:
                    raise HTTPException(404, "找不到直播間")
                if updated_room["status"] == "ended":
                    raise HTTPException(
                        409,
                        "已結束的直播間不能重新開始"
                    )

    updated_room = get_stream_room(room_id)
    return {
        "id": room_id,
        "status": "live",
        "started_at": updated_room["started_at"],
        "server_now": int(time.time()),
    }


@app.post("/api/rooms/{room_id}/token")
def get_stream_token(
    room_id: int,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    room = get_stream_room(room_id)

    if room["status"] == "ended":
        raise HTTPException(409, "直播間已結束")

    is_host = room["host_user_id"] == user["id"]
    if not is_host and room["status"] != "live":
        raise HTTPException(409, "直播尚未開始")

    return {
        "room_id": room_id,
        "role": "host" if is_host else "viewer",
        **create_livekit_token(
            room["livekit_room_name"],
            user,
            can_publish=is_host
        ),
    }


@app.post("/api/rooms/{room_id}/end")
async def end_stream_room(
    room_id: int,
    _=Depends(require_ajax),
    user=Depends(current_user),
):
    room = get_stream_room(room_id)

    if room["host_user_id"] != user["id"]:
        raise HTTPException(403, "只有主播可以結束直播")

    with get_connection() as conn:
        conn.execute("""
            UPDATE stream_rooms
            SET status = 'ended', ended_at = ?
            WHERE id = ? AND status != 'ended'
        """, (int(time.time()), room_id))

    await connection_manager.close_stream(room_id)
    return {"id": room_id, "status": "ended"}


@app.websocket("/ws/streams/{stream_id}")
async def stream_websocket(websocket: WebSocket, stream_id: int):
    if not valid_websocket_origin(websocket):
        await websocket.close(code=4403, reason="Invalid origin")
        return

    token = websocket.cookies.get(SESSION_COOKIE)
    user = get_session_user(token)
    if user is None:
        await websocket.close(code=4401, reason="Authentication required")
        return

    with get_connection() as conn:
        room = conn.execute(
            "SELECT status, host_user_id FROM stream_rooms WHERE id = ?",
            (stream_id,)
        ).fetchone()

    if room is None:
        await websocket.close(code=4404, reason="Stream not found")
        return
    if room["status"] != "live":
        await websocket.close(code=4409, reason="Stream is not live")
        return

    session_hash = token_digest(token)
    await connection_manager.connect(
        stream_id,
        websocket,
        session_hash,
        user["id"],
    )
    try:
        while True:
            try:
                raw_message = await asyncio.wait_for(
                    websocket.receive_text(),
                    timeout=30
                )
            except asyncio.TimeoutError:
                if get_session_user(token) is None:
                    await websocket.close(
                        code=4401,
                        reason="Session expired"
                    )
                    return
                if not room_is_live(stream_id):
                    await websocket.close(
                        code=4409,
                        reason="Stream ended"
                    )
                    return
                continue

            active_user = get_session_user(token)
            if active_user is None or active_user["id"] != user["id"]:
                await websocket.close(
                    code=4401,
                    reason="Session expired"
                )
                return
            if not room_is_live(stream_id):
                await websocket.close(
                    code=4409,
                    reason="Stream ended"
                )
                return

            try:
                event = json.loads(raw_message)
            except json.JSONDecodeError:
                await websocket.send_json({
                    "type": "error",
                    "code": "invalid_event",
                    "message": "Event must be valid JSON",
                })
                continue

            if not isinstance(event, dict):
                await websocket.send_json({
                    "type": "error",
                    "code": "unsupported_event",
                    "message": "Unsupported event type",
                })
                continue

            if event.get("type") == "gift.send":
                data = event.get("data")
                gift_id = data.get("gift_id") if isinstance(data, dict) else None
                if type(gift_id) is not int or gift_id not in GIFTS_BY_ID:
                    await websocket.send_json({
                        "type": "error",
                        "code": "invalid_gift",
                        "message": "Choose a gift from the available catalog",
                    })
                    continue

                if room["host_user_id"] == user["id"]:
                    await websocket.send_json({
                        "type": "error",
                        "code": "host_cannot_gift",
                        "message": "Streamers cannot send gifts in their own stream",
                    })
                    continue

                request_id = data.get("request_id")
                if request_id is not None:
                    if not isinstance(request_id, str):
                        await websocket.send_json({
                            "type": "error",
                            "code": "invalid_request_id",
                            "message": "Gift request ID must be a UUID",
                        })
                        continue
                    try:
                        request_id = str(UUID(request_id))
                    except ValueError:
                        await websocket.send_json({
                            "type": "error",
                            "code": "invalid_request_id",
                            "message": "Gift request ID must be a UUID",
                        })
                        continue

                    if await asyncio.to_thread(
                        gift_request_exists,
                        stream_id,
                        user["id"],
                        request_id,
                    ):
                        continue

                if not connection_manager.allow_gift(user["id"]):
                    await websocket.send_json({
                        "type": "error",
                        "code": "rate_limited",
                        "message": "Please wait before sending another gift",
                    })
                    continue

                result = await asyncio.to_thread(
                    apply_gift_transaction,
                    stream_id,
                    user["id"],
                    gift_id,
                    request_id,
                )
                if result["status"] == "ended":
                    await websocket.close(
                        code=4409,
                        reason="Stream ended"
                    )
                    return
                if result["status"] == "duplicate":
                    continue
                if result["status"] == "insufficient":
                    await websocket.send_json({
                        "type": "error",
                        "code": "insufficient_balance",
                        "message": "Insufficient Balance",
                        "data": {"balance": result["balance"]},
                    })
                    continue

                await connection_manager.broadcast(stream_id, {
                    "type": "gift.received",
                    "data": {
                        **result["event"],
                        "sender_name": user["username"],
                    },
                })
                await connection_manager.broadcast(stream_id, {
                    "type": "gift.leaderboard",
                    "data": {
                        "stream_id": stream_id,
                        "leaders": await asyncio.to_thread(
                            get_stream_leaderboard,
                            stream_id,
                        ),
                    },
                })
                await connection_manager.broadcast_user(user["id"], {
                    "type": "wallet.balance",
                    "data": {"balance": result["balance"]},
                })
                continue

            if event.get("type") != "chat.send":
                await websocket.send_json({
                    "type": "error",
                    "code": "unsupported_event",
                    "message": "Unsupported event type",
                })
                continue

            content = event.get("content")
            if not isinstance(content, str):
                await websocket.send_json({
                    "type": "error",
                    "code": "invalid_content",
                    "message": "Message must be text between 1 and 500 characters",
                })
                continue

            content = content.strip()
            if not 1 <= len(content) <= 500:
                await websocket.send_json({
                    "type": "error",
                    "code": "invalid_content",
                    "message": "Message must be text between 1 and 500 characters",
                })
                continue

            if not connection_manager.allow_message(user["id"]):
                await websocket.send_json({
                    "type": "error",
                    "code": "rate_limited",
                    "message": "Please wait before sending another message",
                })
                continue

            message = create_chat_message(
                stream_id,
                user["id"],
                content
            )
            if message is None:
                await websocket.close(
                    code=4409,
                    reason="Stream ended"
                )
                return
            await connection_manager.broadcast(stream_id, {
                "type": "chat.message",
                **message,
            })
    except WebSocketDisconnect:
        return
    finally:
        await connection_manager.disconnect(websocket)