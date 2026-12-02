from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from backend import main


AJAX_HEADERS = {"X-Requested-With": "XMLHttpRequest"}


class ProfileAndSubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_dir = Path(self.temp_dir.name)
        self.db_dir_patch = patch.object(main, "DB_DIR", db_dir)
        self.db_path_patch = patch.object(main, "DB_PATH", db_dir / "test.db")
        self.db_dir_patch.start()
        self.db_path_patch.start()
        self.addCleanup(self.db_path_patch.stop)
        self.addCleanup(self.db_dir_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

        main.initialize_database()
        with main.get_connection() as conn:
            self.host_id = self.add_user(conn, "paid_host")
            self.viewer_id = self.add_user(conn, "paid_viewer")
            self.other_host_id = self.add_user(conn, "other_host")
            conn.execute(
                "UPDATE users SET subscription_price = 250 WHERE id = ?",
                (self.host_id,),
            )
            self.stream_id = conn.execute("""
                INSERT INTO stream_rooms (
                    livekit_room_name, title, description, host_user_id,
                    status, created_at, started_at
                )
                VALUES (?, ?, ?, ?, 'live', ?, ?)
            """, (
                "paid-live",
                "Paid test stream",
                "A test description",
                self.host_id,
                int(time.time()),
                int(time.time()) - 60,
            )).lastrowid
        main.initialize_database()

        self.host_client = self.make_client(self.host_id, "paid-host-session")
        self.viewer_client = self.make_client(
            self.viewer_id,
            "paid-viewer-session",
        )
        self.guest_client = TestClient(main.app)
        self.guest_client.__enter__()
        self.addCleanup(self.guest_client.__exit__, None, None, None)

    @staticmethod
    def add_user(conn, username):
        return conn.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (username, "not-used"),
        ).lastrowid

    def make_client(self, user_id, token):
        with main.get_connection() as conn:
            conn.execute("""
                INSERT INTO sessions (token_hash, user_id, expires_at)
                VALUES (?, ?, ?)
            """, (
                main.token_digest(token),
                user_id,
                int(time.time()) + 600,
            ))
        client = TestClient(main.app)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        client.cookies.set(main.SESSION_COOKIE, token)
        return client

    def test_profile_requires_session_updates_name_price_and_avatar(self):
        self.assertEqual(self.guest_client.get("/api/profile").status_code, 401)
        updated = self.viewer_client.patch(
            "/api/profile",
            headers=AJAX_HEADERS,
            json={
                "username": "  viewer_new ",
                "subscription_price": 425,
            },
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["username"], "viewer_new")
        self.assertEqual(updated.json()["subscription_price"], 425)
        self.assertEqual(
            self.viewer_client.get("/api/auth/me").json()["username"],
            "viewer_new",
        )

        invalid_price = self.viewer_client.patch(
            "/api/profile",
            headers=AJAX_HEADERS,
            json={"username": "viewer_new", "subscription_price": 0},
        )
        self.assertEqual(invalid_price.status_code, 422)

        image_buffer = BytesIO()
        Image.new("RGB", (18, 12), (90, 40, 180)).save(
            image_buffer,
            format="PNG",
        )
        uploaded = self.viewer_client.post(
            "/api/profile/avatar",
            headers=AJAX_HEADERS,
            files={
                "image": (
                    "not-trusted.png",
                    image_buffer.getvalue(),
                    "image/png",
                )
            },
        )
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        avatar_url = uploaded.json()["avatar_url"]
        self.assertIn("/api/users/", avatar_url)
        served = self.viewer_client.get(avatar_url)
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served.headers["content-type"], "image/webp")
        with Image.open(BytesIO(served.content)) as decoded:
            self.assertEqual(decoded.format, "WEBP")
            self.assertEqual(decoded.size, (256, 256))

        invalid_image = self.viewer_client.post(
            "/api/profile/avatar",
            headers=AJAX_HEADERS,
            files={"image": ("avatar.png", b"not an image", "image/png")},
        )
        self.assertEqual(invalid_image.status_code, 400)
        oversized_image = self.viewer_client.post(
            "/api/profile/avatar",
            headers=AJAX_HEADERS,
            files={
                "image": (
                    "avatar.png",
                    b"x" * (main.MAX_AVATAR_UPLOAD_BYTES + 1),
                    "image/png",
                )
            },
        )
        self.assertEqual(oversized_image.status_code, 413)

    def test_paid_subscription_uses_server_price_and_is_idempotent(self):
        request_id = str(uuid4())
        response = self.viewer_client.post(
            f"/api/streamers/{self.host_id}/subscribe",
            headers=AJAX_HEADERS,
            json={"request_id": request_id, "price": 1},
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertTrue(result["created"])
        self.assertFalse(result["duplicate"])
        self.assertEqual(result["price"], 250)
        self.assertEqual(result["balance"], main.INITIAL_WALLET_BALANCE - 250)
        self.assertGreater(result["expires_at"], int(time.time()))
        current_balance = result["balance"] - 50
        with main.get_connection() as conn:
            conn.execute(
                "UPDATE wallets SET balance = ? WHERE user_id = ?",
                (current_balance, self.viewer_id),
            )

        retry = self.viewer_client.post(
            f"/api/streamers/{self.host_id}/subscribe",
            headers=AJAX_HEADERS,
            json={"request_id": request_id},
        )
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertTrue(retry.json()["duplicate"])
        self.assertEqual(retry.json()["expires_at"], result["expires_at"])
        self.assertEqual(retry.json()["balance"], current_balance)

        second_request = self.viewer_client.post(
            f"/api/streamers/{self.host_id}/subscribe",
            headers=AJAX_HEADERS,
            json={"request_id": str(uuid4())},
        )
        self.assertTrue(second_request.json()["is_subscribed"])
        self.assertFalse(second_request.json()["created"])
        self.assertEqual(
            main.get_wallet_balance(self.viewer_id),
            current_balance,
        )
        with main.get_connection() as conn:
            transactions = conn.execute("""
                SELECT transaction_type, amount, balance_after,
                       related_streamer_user_id, subscription_expires_at
                FROM wallet_transactions
                WHERE user_id = ?
            """, (self.viewer_id,)).fetchall()
            subscription = conn.execute("""
                SELECT source, paid_price, expires_at
                FROM channel_subscriptions
                WHERE subscriber_user_id = ? AND streamer_user_id = ?
            """, (self.viewer_id, self.host_id)).fetchone()
        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0]["transaction_type"], "subscription")
        self.assertEqual(transactions[0]["amount"], -250)
        self.assertEqual(transactions[0]["balance_after"], result["balance"])
        self.assertEqual(
            transactions[0]["related_streamer_user_id"],
            self.host_id,
        )
        self.assertEqual(
            transactions[0]["subscription_expires_at"],
            result["expires_at"],
        )
        self.assertEqual(subscription["source"], "self")
        self.assertEqual(subscription["paid_price"], 250)
        self.assertEqual(subscription["expires_at"], result["expires_at"])

    def test_insufficient_balance_and_concurrent_retry_do_not_double_charge(self):
        with main.get_connection() as conn:
            conn.execute(
                "UPDATE wallets SET balance = 100 WHERE user_id = ?",
                (self.viewer_id,),
            )
        insufficient = self.viewer_client.post(
            f"/api/streamers/{self.host_id}/subscribe",
            headers=AJAX_HEADERS,
            json={"request_id": str(uuid4())},
        )
        self.assertEqual(insufficient.status_code, 409)
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 100)
        self.assertFalse(main.is_channel_subscribed(
            self.viewer_id,
            self.host_id,
        ))

        with main.get_connection() as conn:
            conn.execute(
                "UPDATE wallets SET balance = 1000 WHERE user_id = ?",
                (self.viewer_id,),
            )
        request_id = str(uuid4())
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda _: main.apply_monthly_subscription(
                    self.viewer_id,
                    self.host_id,
                    request_id,
                ),
                range(2),
            ))
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 750)
        self.assertEqual(
            sorted(result["duplicate"] for result in results),
            [False, True],
        )
        with main.get_connection() as conn:
            count = conn.execute("""
                SELECT COUNT(*) FROM wallet_transactions
                WHERE user_id = ? AND transaction_type = 'subscription'
            """, (self.viewer_id,)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_expired_subscription_can_be_purchased_for_a_new_month(self):
        first = self.viewer_client.post(
            f"/api/streamers/{self.host_id}/subscribe",
            headers=AJAX_HEADERS,
            json={"request_id": str(uuid4())},
        )
        self.assertEqual(first.status_code, 200, first.text)
        with main.get_connection() as conn:
            conn.execute("""
                UPDATE channel_subscriptions
                SET expires_at = ?
                WHERE subscriber_user_id = ? AND streamer_user_id = ?
            """, (int(time.time()) - 1, self.viewer_id, self.host_id))

        renewal_time = int(time.time()) + 5
        with patch.object(main.time, "time", return_value=renewal_time):
            renewed = self.viewer_client.post(
                f"/api/streamers/{self.host_id}/subscribe",
                headers=AJAX_HEADERS,
                json={"request_id": str(uuid4())},
            )
        self.assertEqual(renewed.status_code, 200, renewed.text)
        self.assertTrue(renewed.json()["created"])
        self.assertGreater(renewed.json()["expires_at"], first.json()["expires_at"])
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 99_500)
        with main.get_connection() as conn:
            transaction_count = conn.execute("""
                SELECT COUNT(*) FROM wallet_transactions
                WHERE user_id = ? AND transaction_type = 'subscription'
            """, (self.viewer_id,)).fetchone()[0]
        self.assertEqual(transaction_count, 2)

    def test_paid_subscription_notifies_viewer_and_streamer_websockets(self):
        request = {"request_id": str(uuid4())}
        with (
            self.host_client.websocket_connect(
                f"/ws/streams/{self.stream_id}",
                headers={"origin": "http://testserver"},
            ) as host_socket,
            self.viewer_client.websocket_connect(
                f"/ws/streams/{self.stream_id}",
                headers={"origin": "http://testserver"},
            ) as viewer_socket,
        ):
            purchased = self.viewer_client.post(
                f"/api/streamers/{self.host_id}/subscribe",
                headers=AJAX_HEADERS,
                json=request,
            )
            self.assertEqual(purchased.status_code, 200, purchased.text)
            host_events = [
                host_socket.receive_json(),
                host_socket.receive_json(),
            ]
            viewer_events = [
                viewer_socket.receive_json(),
                viewer_socket.receive_json(),
                viewer_socket.receive_json(),
            ]

        self.assertTrue(all(
            event["type"] == "subscription.updated"
            for event in host_events + viewer_events[:2]
        ))
        self.assertTrue(all(
            event["data"]["is_subscribed"] is True
            and event["data"]["expires_at"] == purchased.json()["expires_at"]
            for event in host_events + viewer_events[:2]
        ))
        self.assertEqual(viewer_events[2]["type"], "wallet.balance")
        self.assertEqual(
            viewer_events[2]["data"]["balance"],
            main.INITIAL_WALLET_BALANCE - 250,
        )

    def test_month_expiration_clamps_calendar_month_end(self):
        start = int(datetime(2024, 1, 31, 12, 30, tzinfo=timezone.utc).timestamp())
        expires_at = main.add_calendar_month(start)
        self.assertEqual(
            datetime.fromtimestamp(expires_at, timezone.utc),
            datetime(2024, 2, 29, 12, 30, tzinfo=timezone.utc),
        )

    def test_chat_history_marks_current_stream_subscriber(self):
        now = int(time.time())
        with main.get_connection() as conn:
            conn.execute("""
                INSERT INTO channel_subscriptions (
                    subscriber_user_id, streamer_user_id, source,
                    created_at, expires_at, paid_price
                )
                VALUES (?, ?, 'self', ?, ?, 250)
            """, (self.viewer_id, self.host_id, now, now + 60))
            conn.execute("""
                INSERT INTO messages (stream_id, user_id, content, created_at)
                VALUES (?, ?, 'hello subscriber', ?)
            """, (self.stream_id, self.viewer_id, now))
        history = self.viewer_client.get(
            f"/api/rooms/{self.stream_id}/messages"
        )
        self.assertEqual(history.status_code, 200, history.text)
        self.assertTrue(history.json()[0]["is_subscriber"])
        self.assertEqual(history.json()[0]["username"], "paid_viewer")

        with main.get_connection() as conn:
            conn.execute("""
                UPDATE channel_subscriptions
                SET expires_at = ?
                WHERE subscriber_user_id = ? AND streamer_user_id = ?
            """, (now - 1, self.viewer_id, self.host_id))
        expired = self.viewer_client.get(
            f"/api/rooms/{self.stream_id}/messages"
        )
        self.assertFalse(expired.json()[0]["is_subscriber"])


class LegacySubscriptionMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        db_dir = Path(self.temp_dir.name)
        self.db_dir_patch = patch.object(main, "DB_DIR", db_dir)
        self.db_path_patch = patch.object(main, "DB_PATH", db_dir / "legacy.db")
        self.db_dir_patch.start()
        self.db_path_patch.start()
        self.addCleanup(self.db_path_patch.stop)
        self.addCleanup(self.db_dir_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

    def test_legacy_data_is_preserved_and_grace_period_is_applied_once(self):
        conn = sqlite3.connect(main.DB_PATH)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript("""
            CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL
            );
            CREATE TABLE sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            CREATE TABLE stream_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                livekit_room_name TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 100),
                host_user_id INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('created', 'live', 'ended')),
                created_at INTEGER NOT NULL,
                started_at INTEGER,
                ended_at INTEGER,
                FOREIGN KEY (host_user_id) REFERENCES users(id) ON DELETE RESTRICT
            );
            CREATE TABLE channel_subscriptions (
                subscriber_user_id INTEGER NOT NULL,
                streamer_user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'active' CHECK(status = 'active'),
                source TEXT NOT NULL CHECK(source IN ('self', 'gift')),
                gift_sender_user_id INTEGER,
                created_at INTEGER NOT NULL,
                PRIMARY KEY (subscriber_user_id, streamer_user_id),
                FOREIGN KEY (subscriber_user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (streamer_user_id) REFERENCES users(id) ON DELETE RESTRICT,
                FOREIGN KEY (gift_sender_user_id) REFERENCES users(id) ON DELETE RESTRICT
            );
            CREATE TABLE gift_subscription_batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_user_id INTEGER NOT NULL,
                streamer_user_id INTEGER NOT NULL,
                request_id TEXT NOT NULL,
                requested_quantity INTEGER NOT NULL,
                assigned_quantity INTEGER NOT NULL DEFAULT 0,
                pending_quantity INTEGER NOT NULL DEFAULT 0,
                assigned_immediately INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                UNIQUE(sender_user_id, request_id),
                UNIQUE(id, streamer_user_id),
                FOREIGN KEY (sender_user_id) REFERENCES users(id) ON DELETE RESTRICT,
                FOREIGN KEY (streamer_user_id) REFERENCES users(id) ON DELETE RESTRICT
            );
            CREATE TABLE gift_subscription_units (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL,
                streamer_user_id INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending', 'assigned')),
                recipient_user_id INTEGER,
                created_at INTEGER NOT NULL,
                assigned_at INTEGER,
                UNIQUE(streamer_user_id, recipient_user_id),
                FOREIGN KEY (batch_id) REFERENCES gift_subscription_batches(id) ON DELETE RESTRICT,
                FOREIGN KEY (batch_id, streamer_user_id)
                    REFERENCES gift_subscription_batches(id, streamer_user_id) ON DELETE RESTRICT,
                FOREIGN KEY (streamer_user_id) REFERENCES users(id) ON DELETE RESTRICT,
                FOREIGN KEY (recipient_user_id) REFERENCES users(id) ON DELETE RESTRICT,
                FOREIGN KEY (recipient_user_id, streamer_user_id)
                    REFERENCES channel_subscriptions(subscriber_user_id, streamer_user_id) ON DELETE RESTRICT
            );
            CREATE INDEX idx_gift_subscription_units_pending
                ON gift_subscription_units(streamer_user_id, status, id);
            CREATE TABLE gift_events (
                event_id TEXT PRIMARY KEY,
                stream_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                gift_id INTEGER NOT NULL,
                request_id TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE wallets (
                user_id INTEGER PRIMARY KEY,
                balance INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE wallet_transactions (
                transaction_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                transaction_type TEXT NOT NULL
                    CHECK(transaction_type IN ('topup', 'gift')),
                amount INTEGER NOT NULL CHECK(amount != 0),
                balance_after INTEGER NOT NULL,
                idempotency_key TEXT NOT NULL,
                related_gift_event_id TEXT UNIQUE,
                created_at TEXT NOT NULL,
                UNIQUE(user_id, idempotency_key),
                CHECK(
                    (transaction_type = 'topup' AND amount > 0
                     AND related_gift_event_id IS NULL)
                    OR
                    (transaction_type = 'gift' AND amount < 0
                     AND related_gift_event_id IS NOT NULL)
                ),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                FOREIGN KEY (related_gift_event_id)
                    REFERENCES gift_events(event_id) ON DELETE RESTRICT
            );
            INSERT INTO users (id, username, password_hash) VALUES
                (1, 'legacy_host', 'hash'),
                (2, 'legacy_viewer', 'hash'),
                (3, 'legacy_sender', 'hash');
            INSERT INTO wallets (user_id, balance, created_at, updated_at)
                VALUES (2, 4321, 1, 1);
            INSERT INTO stream_rooms (
                id, livekit_room_name, title, host_user_id,
                status, created_at, started_at
            ) VALUES (1, 'legacy-live', 'Legacy stream', 1, 'live', 1, 1);
            INSERT INTO channel_subscriptions (
                subscriber_user_id, streamer_user_id, status, source,
                gift_sender_user_id, created_at
            ) VALUES (2, 1, 'active', 'self', NULL, 100);
            INSERT INTO gift_subscription_batches (
                id, sender_user_id, streamer_user_id, request_id,
                requested_quantity, pending_quantity, created_at
            ) VALUES (1, 3, 1, 'legacy-request', 1, 1, 100);
            INSERT INTO gift_subscription_units (
                id, batch_id, streamer_user_id, status, created_at
            ) VALUES (1, 1, 1, 'pending', 100);
            INSERT INTO wallet_transactions (
                transaction_id, user_id, transaction_type, amount,
                balance_after, idempotency_key, created_at
            ) VALUES (1, 2, 'topup', 1000, 4321, 'topup:legacy', 'legacy');
        """)
        conn.commit()
        conn.close()

        before_migration = int(time.time())
        main.initialize_database()
        with main.get_connection() as conn:
            old_subscription = conn.execute("""
                SELECT source, paid_price, expires_at
                FROM channel_subscriptions
                WHERE subscriber_user_id = 2 AND streamer_user_id = 1
            """).fetchone()
            wallet_balance = conn.execute(
                "SELECT balance FROM wallets WHERE user_id = 2"
            ).fetchone()["balance"]
            transaction = conn.execute("""
                SELECT transaction_type, amount, idempotency_key
                FROM wallet_transactions WHERE transaction_id = 1
            """).fetchone()
            unit = conn.execute(
                "SELECT status FROM gift_subscription_units WHERE id = 1"
            ).fetchone()
            grace_expiry = old_subscription["expires_at"]

        self.assertEqual(old_subscription["source"], "self")
        self.assertEqual(old_subscription["paid_price"], 0)
        self.assertGreaterEqual(
            grace_expiry,
            main.add_calendar_month(before_migration),
        )
        self.assertEqual(wallet_balance, 4321)
        self.assertEqual(
            (transaction["transaction_type"], transaction["amount"],
             transaction["idempotency_key"]),
            ("topup", 1000, "topup:legacy"),
        )
        self.assertEqual(unit["status"], "pending")

        main.initialize_database()
        with main.get_connection() as conn:
            renewed_expiry = conn.execute("""
                SELECT expires_at FROM channel_subscriptions
                WHERE subscriber_user_id = 2 AND streamer_user_id = 1
            """).fetchone()["expires_at"]
            conn.execute("""
                UPDATE channel_subscriptions
                SET expires_at = ?
                WHERE subscriber_user_id = 2 AND streamer_user_id = 1
            """, (int(time.time()) - 1,))
            conn.execute("""
                INSERT INTO gift_subscription_batches (
                    sender_user_id, streamer_user_id, request_id,
                    requested_quantity, pending_quantity, created_at
                ) VALUES (3, 1, 'second-request', 1, 1, ?)
            """, (int(time.time()),))
            second_batch = conn.execute(
                "SELECT last_insert_rowid()"
            ).fetchone()[0]
            conn.execute("""
                INSERT INTO gift_subscription_units (
                    batch_id, streamer_user_id, status, created_at
                ) VALUES (?, 1, 'pending', ?)
            """, (second_batch, int(time.time())))

        self.assertEqual(renewed_expiry, grace_expiry)
        first_gift = main.assign_pending_gift_subscription(1, 2)
        self.assertIsNotNone(first_gift)
        with main.get_connection() as conn:
            conn.execute("""
                UPDATE channel_subscriptions
                SET expires_at = ?
                WHERE subscriber_user_id = 2 AND streamer_user_id = 1
            """, (int(time.time()) - 1,))
        second_gift = main.assign_pending_gift_subscription(1, 2)
        self.assertIsNotNone(second_gift)
        with main.get_connection() as conn:
            assigned_units = conn.execute("""
                SELECT COUNT(*) FROM gift_subscription_units
                WHERE streamer_user_id = 1
                  AND recipient_user_id = 2
                  AND status = 'assigned'
            """).fetchone()[0]
            foreign_key_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        self.assertEqual(assigned_units, 2)
        self.assertEqual(foreign_key_errors, [])


if __name__ == "__main__":
    unittest.main()
