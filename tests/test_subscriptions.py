import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import main


AJAX_HEADERS = {"X-Requested-With": "XMLHttpRequest"}


class SubscriptionSystemTests(unittest.TestCase):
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

        self.livekit_env_patch = patch.dict(os.environ, {
            "LIVEKIT_URL": "wss://test.livekit.cloud",
            "LIVEKIT_API_KEY": "test-key",
            "LIVEKIT_API_SECRET": "test-secret-that-is-at-least-32-bytes",
        })
        self.livekit_env_patch.start()
        self.addCleanup(self.livekit_env_patch.stop)
        main.initialize_database()

        with main.get_connection() as conn:
            self.host_id = self.add_user(conn, "sub_host")
            self.sender_id = self.add_user(conn, "sub_sender")
            self.viewer_ids = [
                self.add_user(conn, f"sub_viewer_{index}")
                for index in range(1, 7)
            ]
            self.stream_id = conn.execute("""
                INSERT INTO stream_rooms (
                    livekit_room_name, title, host_user_id, status,
                    created_at, started_at
                )
                VALUES (?, ?, ?, 'live', ?, ?)
            """, (
                "subscription-live",
                "Subscription test",
                self.host_id,
                int(time.time()),
                int(time.time()) - 90,
            )).lastrowid

        self.clients = {}
        self.host_client = self.make_client(self.host_id, "sub-host-session")
        self.sender_client = self.make_client(
            self.sender_id,
            "sub-sender-session",
        )
        self.viewer_clients = {
            user_id: self.make_client(
                user_id,
                f"sub-viewer-session-{user_id}",
            )
            for user_id in self.viewer_ids
        }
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
        self.clients[user_id] = client
        return client

    def gift_request(self, quantity, request_id=None):
        return {
            "quantity": quantity,
            "request_id": str(request_id or uuid4()),
        }

    def test_subscription_is_persistent_unique_and_bound_to_streamer(self):
        path = f"/api/streamers/{self.host_id}/subscribe"
        request = {"request_id": str(uuid4())}
        first = self.viewer_clients[self.viewer_ids[0]].post(
            path,
            headers=AJAX_HEADERS,
            json=request,
        )
        duplicate = self.viewer_clients[self.viewer_ids[0]].post(
            path,
            headers=AJAX_HEADERS,
            json=request,
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["created"])
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertTrue(duplicate.json()["duplicate"])

        self.assertEqual(
            self.guest_client.post(path, headers=AJAX_HEADERS).status_code,
            401,
        )
        self.assertEqual(
            self.host_client.post(
                f"/api/streamers/{self.host_id}/subscribe",
                headers=AJAX_HEADERS,
                json={"request_id": str(uuid4())},
            ).status_code,
            409,
        )

        with main.get_connection() as conn:
            count = conn.execute("""
                SELECT COUNT(*)
                FROM channel_subscriptions
                WHERE subscriber_user_id = ? AND streamer_user_id = ?
            """, (self.viewer_ids[0], self.host_id)).fetchone()[0]
            relation = conn.execute("""
                SELECT source, gift_sender_user_id
                FROM channel_subscriptions
                WHERE subscriber_user_id = ? AND streamer_user_id = ?
            """, (self.viewer_ids[0], self.host_id)).fetchone()
        self.assertEqual(count, 1)
        self.assertEqual(relation["source"], "self")
        self.assertIsNone(relation["gift_sender_user_id"])

        self.host_client.post(
            f"/api/rooms/{self.stream_id}/end",
            headers=AJAX_HEADERS,
        )
        new_room = self.host_client.post(
            "/api/rooms",
            headers=AJAX_HEADERS,
            json={"title": "Restarted session"},
        ).json()
        self.host_client.post(
            f"/api/rooms/{new_room['id']}/start",
            headers=AJAX_HEADERS,
        )
        details = self.viewer_clients[self.viewer_ids[0]].get(
            f"/api/rooms/{new_room['id']}"
        )
        self.assertEqual(details.status_code, 200, details.text)
        self.assertTrue(details.json()["is_subscribed"])
        self.assertEqual(details.json()["host_user_id"], self.host_id)
        self.assertIsNotNone(details.json()["started_at"])

    def test_gift_subscriptions_randomly_assign_and_request_is_idempotent(self):
        eligible = set(self.viewer_ids[:3])
        request = self.gift_request(3)
        with patch.object(
            main,
            "list_livekit_participant_user_ids",
            new=AsyncMock(return_value={
                self.host_id,
                self.sender_id,
                *eligible,
            }),
        ):
            first = self.sender_client.post(
                f"/api/rooms/{self.stream_id}/gift-subscriptions",
                headers=AJAX_HEADERS,
                json=request,
            )
            retry = self.sender_client.post(
                f"/api/rooms/{self.stream_id}/gift-subscriptions",
                headers=AJAX_HEADERS,
                json=request,
            )

        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["total_gifted"], 3)
        self.assertEqual(first.json()["assigned_immediately"], 3)
        self.assertEqual(first.json()["pending_gifts"], 0)
        self.assertEqual(retry.json()["batch_id"], first.json()["batch_id"])
        self.assertEqual(retry.json()["assigned_immediately"], 3)

        with main.get_connection() as conn:
            subscriptions = conn.execute("""
                SELECT subscriber_user_id, gift_sender_user_id, source,
                       paid_price, expires_at
                FROM channel_subscriptions
                WHERE streamer_user_id = ?
            """, (self.host_id,)).fetchall()
            batch_count = conn.execute(
                "SELECT COUNT(*) FROM gift_subscription_batches"
            ).fetchone()[0]
            unit_count = conn.execute(
                "SELECT COUNT(*) FROM gift_subscription_units"
            ).fetchone()[0]
        self.assertEqual(
            {row["subscriber_user_id"] for row in subscriptions},
            eligible,
        )
        self.assertTrue(all(row["source"] == "gift" for row in subscriptions))
        self.assertTrue(all(
            row["gift_sender_user_id"] == self.sender_id
            for row in subscriptions
        ))
        self.assertTrue(all(row["paid_price"] == 0 for row in subscriptions))
        self.assertTrue(all(
            row["expires_at"] > int(time.time())
            for row in subscriptions
        ))
        self.assertEqual(main.get_wallet_balance(self.sender_id), 100000)
        self.assertEqual(batch_count, 1)
        self.assertEqual(unit_count, 3)

    def test_pending_gifts_are_claimed_only_by_verified_unsubscribed_viewers(self):
        eligible = set(self.viewer_ids[:2])
        participants = {
            self.host_id,
            self.sender_id,
            *eligible,
            self.viewer_ids[2],
        }
        with main.get_connection() as conn:
            conn.execute("""
                INSERT INTO channel_subscriptions (
                    subscriber_user_id, streamer_user_id, source, created_at
                )
                VALUES (?, ?, 'self', ?)
            """, (self.viewer_ids[2], self.host_id, int(time.time())))

        with patch.object(
            main,
            "list_livekit_participant_user_ids",
            new=AsyncMock(return_value=participants),
        ):
            response = self.sender_client.post(
                f"/api/rooms/{self.stream_id}/gift-subscriptions",
                headers=AJAX_HEADERS,
                json=self.gift_request(5),
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["assigned_immediately"], 2)
        self.assertEqual(response.json()["pending_gifts"], 3)

        self.host_client.post(
            f"/api/rooms/{self.stream_id}/end",
            headers=AJAX_HEADERS,
        )
        restarted_room = self.host_client.post(
            "/api/rooms",
            headers=AJAX_HEADERS,
            json={"title": "Pending gifts after restart"},
        ).json()
        self.host_client.post(
            f"/api/rooms/{restarted_room['id']}/start",
            headers=AJAX_HEADERS,
        )
        self.stream_id = restarted_room["id"]
        path = f"/api/rooms/{self.stream_id}/presence"
        with patch.object(
            main,
            "list_livekit_participant_user_ids",
            new=AsyncMock(return_value=participants),
        ):
            page_load = self.viewer_clients[self.viewer_ids[3]].get(path)
            not_watching = self.viewer_clients[self.viewer_ids[3]].post(
                path,
                headers=AJAX_HEADERS,
            )
            already_subscribed = self.viewer_clients[self.viewer_ids[2]].post(
                path,
                headers=AJAX_HEADERS,
            )
        self.assertEqual(page_load.status_code, 200, page_load.text)
        self.assertEqual(page_load.json()["viewer_count"], len(
            participants - {self.host_id}
        ))
        self.assertEqual(not_watching.status_code, 409)
        self.assertEqual(already_subscribed.status_code, 200)
        self.assertFalse(already_subscribed.json()["gift_assigned"])
        with main.get_connection() as conn:
            self.assertEqual(conn.execute("""
                SELECT pending_quantity
                FROM gift_subscription_batches
            """).fetchone()["pending_quantity"], 3)

        for user_id in self.viewer_ids[3:6]:
            participants.add(user_id)
            balance_before = main.get_wallet_balance(user_id)
            with patch.object(
                main,
                "list_livekit_participant_user_ids",
                new=AsyncMock(return_value=participants),
            ):
                claimed = self.viewer_clients[user_id].post(
                    path,
                    headers=AJAX_HEADERS,
                )
            self.assertEqual(claimed.status_code, 200, claimed.text)
            self.assertTrue(claimed.json()["gift_assigned"])
            self.assertTrue(claimed.json()["is_subscribed"])
            self.assertEqual(main.get_wallet_balance(user_id), balance_before)
            subscription = main.get_active_channel_subscription(
                user_id,
                self.host_id,
            )
            self.assertEqual(subscription["source"], "gift")
            self.assertEqual(subscription["paid_price"], 0)

        with main.get_connection() as conn:
            batch = conn.execute(
                "SELECT * FROM gift_subscription_batches"
            ).fetchone()
            unit_counts = conn.execute("""
                SELECT status, COUNT(*) AS quantity
                FROM gift_subscription_units
                GROUP BY status
            """).fetchall()
            assigned_recipients = conn.execute("""
                SELECT recipient_user_id
                FROM gift_subscription_units
                WHERE status = 'assigned'
            """).fetchall()
        self.assertEqual(batch["assigned_quantity"], 5)
        self.assertEqual(batch["pending_quantity"], 0)
        self.assertEqual(batch["assigned_immediately"], 2)
        self.assertEqual(
            {row["status"]: row["quantity"] for row in unit_counts},
            {"assigned": 5},
        )
        self.assertEqual(
            len({row["recipient_user_id"] for row in assigned_recipients}),
            5,
        )

    def test_livekit_presence_controls_viewer_count_and_pending_claims(self):
        path = f"/api/rooms/{self.stream_id}/presence"
        participants = {
            self.host_id,
            self.viewer_ids[0],
            self.viewer_ids[1],
        }
        with patch.object(
            main,
            "list_livekit_participant_user_ids",
            new=AsyncMock(return_value=participants),
        ):
            response = self.viewer_clients[self.viewer_ids[0]].get(path)
            confirmed = self.viewer_clients[self.viewer_ids[0]].post(
                path,
                headers=AJAX_HEADERS,
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["viewer_count"], 2)
        self.assertEqual(confirmed.json()["viewer_count"], 2)

        with patch.object(
            main,
            "list_livekit_participant_user_ids",
            new=AsyncMock(return_value={self.host_id}),
        ):
            host_presence = self.host_client.get(path)
        self.assertEqual(host_presence.json()["viewer_count"], 0)

        with patch.object(
            main,
            "list_livekit_participant_user_ids",
            new=AsyncMock(return_value={self.host_id}),
        ):
            unverified = self.viewer_clients[self.viewer_ids[0]].post(
                path,
                headers=AJAX_HEADERS,
            )
        self.assertEqual(unverified.status_code, 409)

    def test_concurrent_batches_cannot_assign_duplicate_subscriptions(self):
        request_ids = [str(uuid4()), str(uuid4())]
        participant_ids = {self.viewer_ids[0]}

        def create_batch(request_id):
            return main.create_gift_subscription_batch(
                self.stream_id,
                self.sender_id,
                1,
                request_id,
                participant_ids,
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(create_batch, request_ids))

        self.assertEqual(
            sorted(result["assigned_immediately"] for result in results),
            [0, 1],
        )
        self.assertEqual(
            sum(result["pending_gifts"] for result in results),
            1,
        )
        with main.get_connection() as conn:
            subscription_count = conn.execute("""
                SELECT COUNT(*)
                FROM channel_subscriptions
                WHERE subscriber_user_id = ? AND streamer_user_id = ?
            """, (self.viewer_ids[0], self.host_id)).fetchone()[0]
            unit_count = conn.execute(
                "SELECT COUNT(*) FROM gift_subscription_units"
            ).fetchone()[0]
        self.assertEqual(subscription_count, 1)
        self.assertEqual(unit_count, 2)

    def test_simultaneous_pending_claims_are_unique(self):
        created = main.create_gift_subscription_batch(
            self.stream_id,
            self.sender_id,
            2,
            str(uuid4()),
            set(),
        )
        self.assertEqual(created["pending_gifts"], 2)

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(
                lambda user_id: main.assign_pending_gift_subscription(
                    self.stream_id,
                    user_id,
                ),
                self.viewer_ids[:2],
            ))

        self.assertEqual(
            {result["recipient_user_id"] for result in results if result},
            set(self.viewer_ids[:2]),
        )
        with main.get_connection() as conn:
            batch = conn.execute(
                "SELECT * FROM gift_subscription_batches"
            ).fetchone()
            unit_recipients = conn.execute("""
                SELECT recipient_user_id
                FROM gift_subscription_units
                WHERE status = 'assigned'
            """).fetchall()
        self.assertEqual(batch["assigned_quantity"], 2)
        self.assertEqual(batch["pending_quantity"], 0)
        self.assertEqual(
            {row["recipient_user_id"] for row in unit_recipients},
            set(self.viewer_ids[:2]),
        )

    def test_gift_quantity_and_ajax_validation(self):
        path = f"/api/rooms/{self.stream_id}/gift-subscriptions"
        response = self.sender_client.post(
            path,
            json=self.gift_request(21),
        )
        self.assertEqual(response.status_code, 403)
        invalid_quantity = self.sender_client.post(
            path,
            headers=AJAX_HEADERS,
            json=self.gift_request(21),
        )
        self.assertEqual(invalid_quantity.status_code, 422)


if __name__ == "__main__":
    unittest.main()
