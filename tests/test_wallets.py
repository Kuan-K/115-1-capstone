from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from backend import main


AJAX_HEADERS = {"X-Requested-With": "XMLHttpRequest"}
WS_HEADERS = {"origin": "http://testserver"}


class WalletSystemTests(unittest.TestCase):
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
        main.connection_manager.connections.clear()
        main.connection_manager.stream_by_connection.clear()
        main.connection_manager.session_by_connection.clear()
        main.connection_manager.user_by_connection.clear()
        main.connection_manager.gift_times.clear()
        with main.get_connection() as conn:
            self.host_id = conn.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                ("wallet_host", "not-used")
            ).lastrowid
            self.viewer_id = conn.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                ("wallet_viewer", "not-used")
            ).lastrowid
            self.other_id = conn.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                ("wallet_other", "not-used")
            ).lastrowid
            self.stream_id = conn.execute("""
                INSERT INTO stream_rooms
                    (livekit_room_name, title, host_user_id, status, created_at)
                VALUES (?, ?, ?, 'live', ?)
            """, (
                "wallet-live",
                "Wallet test stream",
                self.host_id,
                int(time.time()),
            )).lastrowid
            self.other_stream_id = conn.execute("""
                INSERT INTO stream_rooms
                    (livekit_room_name, title, host_user_id, status, created_at)
                VALUES (?, ?, ?, 'live', ?)
            """, (
                "wallet-other",
                "Other wallet stream",
                self.host_id,
                int(time.time()),
            )).lastrowid
        main.initialize_database()

        self.host_token = self.create_session(self.host_id)
        self.viewer_token = self.create_session(self.viewer_id)
        self.other_token = self.create_session(self.other_id)
        self.client = TestClient(main.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def create_session(self, user_id):
        token = secrets.token_urlsafe(32)
        with main.get_connection() as conn:
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                (main.token_digest(token), user_id, int(time.time()) + 600)
            )
        return token

    def test_existing_wallet_backfill_is_idempotent_and_registration_creates_wallet(self):
        with main.get_connection() as conn:
            self.assertEqual(conn.execute(
                "SELECT balance FROM wallets WHERE user_id = ?",
                (self.viewer_id,)
            ).fetchone()["balance"], main.INITIAL_WALLET_BALANCE)
            conn.execute(
                "UPDATE wallets SET balance = 12345 WHERE user_id = ?",
                (self.viewer_id,)
            )

        main.initialize_database()
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 12345)

        response = self.client.post(
            "/api/auth/register",
            headers=AJAX_HEADERS,
            json={"username": "wallet_new", "password": "valid-password"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        with main.get_connection() as conn:
            row = conn.execute(
                "SELECT balance FROM wallets WHERE user_id = ?",
                (response.json()["id"],)
            ).fetchone()
        self.assertEqual(row["balance"], main.INITIAL_WALLET_BALANCE)

    def test_balance_endpoint_requires_session_and_topup_is_idempotent(self):
        self.client.cookies.delete(main.SESSION_COOKIE)
        self.assertEqual(self.client.get("/api/wallet/balance").status_code, 401)
        self.assertEqual(self.client.post(
            "/api/wallet/topups",
            headers=AJAX_HEADERS,
            json={"amount": 100, "request_id": str(uuid4())},
        ).status_code, 401)

        self.client.cookies.set(main.SESSION_COOKIE, self.viewer_token)
        self.assertEqual(
            self.client.get("/api/wallet/balance").json()["balance"],
            main.INITIAL_WALLET_BALANCE,
        )
        request_id = str(uuid4())
        payload = {"amount": 10000, "request_id": request_id}
        first = self.client.post(
            "/api/wallet/topups",
            headers=AJAX_HEADERS,
            json=payload,
        )
        retry = self.client.post(
            "/api/wallet/topups",
            headers=AJAX_HEADERS,
            json=payload,
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertFalse(first.json()["duplicate"])
        self.assertTrue(retry.json()["duplicate"])
        self.assertEqual(first.json()["balance"], 110000)
        self.assertEqual(retry.json()["transaction_id"], first.json()["transaction_id"])

        conflict = self.client.post(
            "/api/wallet/topups",
            headers=AJAX_HEADERS,
            json={"amount": 10001, "request_id": request_id},
        )
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 110000)
        with main.get_connection() as conn:
            count = conn.execute("""
                SELECT COUNT(*) FROM wallet_transactions
                WHERE user_id = ? AND transaction_type = 'topup'
            """, (self.viewer_id,)).fetchone()[0]
        self.assertEqual(count, 1)

    def test_topup_rejects_non_positive_non_integer_and_over_limit_values(self):
        self.client.cookies.set(main.SESSION_COOKIE, self.viewer_token)
        invalid_amounts = [0, -1, 1.5, "12", None, main.MAX_TOPUP_AMOUNT + 1]
        for amount in invalid_amounts:
            with self.subTest(amount=amount):
                response = self.client.post(
                    "/api/wallet/topups",
                    headers=AJAX_HEADERS,
                    json={"amount": amount, "request_id": str(uuid4())},
                )
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 100000)

    def test_gift_debit_event_and_leaderboard_broadcast_follow_commit(self):
        self.client.cookies.set(main.SESSION_COOKIE, self.host_token)
        with self.client.websocket_connect(
            f"/ws/streams/{self.stream_id}",
            headers=WS_HEADERS,
        ) as host:
            self.client.cookies.set(main.SESSION_COOKIE, self.viewer_token)
            with self.client.websocket_connect(
                f"/ws/streams/{self.stream_id}",
                headers=WS_HEADERS,
            ) as viewer:
                viewer.send_json({
                    "type": "gift.send",
                    "data": {"gift_id": 2, "request_id": str(uuid4())},
                })
                host_gift = host.receive_json()
                viewer_gift = viewer.receive_json()
                self.assertEqual(host_gift, viewer_gift)
                self.assertEqual(host_gift["type"], "gift.received")
                self.assertEqual(host_gift["data"]["sender_name"], "wallet_viewer")

                host_leaderboard = host.receive_json()
                viewer_leaderboard = viewer.receive_json()
                self.assertEqual(host_leaderboard, viewer_leaderboard)
                self.assertEqual(host_leaderboard["type"], "gift.leaderboard")
                self.assertEqual(
                    host_leaderboard["data"]["leaders"][0]["total_coins"],
                    50,
                )
                balance_event = viewer.receive_json()
                self.assertEqual(balance_event["type"], "wallet.balance")
                self.assertEqual(balance_event["data"]["balance"], 99950)

        self.assertEqual(main.get_wallet_balance(self.viewer_id), 99950)
        with main.get_connection() as conn:
            event = conn.execute(
                "SELECT event_id FROM gift_events WHERE stream_id = ?",
                (self.stream_id,)
            ).fetchone()
            transaction = conn.execute("""
                SELECT amount, balance_after, related_gift_event_id
                FROM wallet_transactions
                WHERE user_id = ? AND transaction_type = 'gift'
            """, (self.viewer_id,)).fetchone()
        self.assertEqual(transaction["amount"], -50)
        self.assertEqual(transaction["balance_after"], 99950)
        self.assertEqual(transaction["related_gift_event_id"], event["event_id"])

    def test_insufficient_balance_creates_no_success_event_or_transaction(self):
        with main.get_connection() as conn:
            conn.execute(
                "UPDATE wallets SET balance = 49 WHERE user_id = ?",
                (self.viewer_id,)
            )
        self.client.cookies.set(main.SESSION_COOKIE, self.host_token)
        with self.client.websocket_connect(
            f"/ws/streams/{self.stream_id}",
            headers=WS_HEADERS,
        ) as host:
            self.client.cookies.set(main.SESSION_COOKIE, self.viewer_token)
            with self.client.websocket_connect(
                f"/ws/streams/{self.stream_id}",
                headers=WS_HEADERS,
            ) as viewer:
                viewer.send_json({
                    "type": "gift.send",
                    "data": {"gift_id": 2, "request_id": str(uuid4())},
                })
                error = viewer.receive_json()
                self.assertEqual(error["type"], "error")
                self.assertEqual(error["code"], "insufficient_balance")
                self.assertEqual(error["message"], "Insufficient Balance")
                self.assertEqual(error["data"]["balance"], 49)

        self.assertEqual(main.get_wallet_balance(self.viewer_id), 49)
        with main.get_connection() as conn:
            event_count = conn.execute(
                "SELECT COUNT(*) FROM gift_events WHERE stream_id = ?",
                (self.stream_id,)
            ).fetchone()[0]
            transaction_count = conn.execute(
                "SELECT COUNT(*) FROM wallet_transactions WHERE user_id = ?",
                (self.viewer_id,)
            ).fetchone()[0]
        self.assertEqual(event_count, 0)
        self.assertEqual(transaction_count, 0)

    def test_concurrent_gifts_never_overdraw_and_duplicate_is_not_charged_twice(self):
        with main.get_connection() as conn:
            conn.execute(
                "UPDATE wallets SET balance = 20 WHERE user_id = ?",
                (self.viewer_id,)
            )

        def send_one(_):
            return main.apply_gift_transaction(
                self.stream_id,
                self.viewer_id,
                1,
                str(uuid4()),
            )["status"]

        with ThreadPoolExecutor(max_workers=5) as executor:
            results = list(executor.map(send_one, range(5)))
        self.assertEqual(results.count("success"), 2)
        self.assertEqual(results.count("insufficient"), 3)
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 0)

        with main.get_connection() as conn:
            conn.execute(
                "UPDATE wallets SET balance = 100 WHERE user_id = ?",
                (self.viewer_id,)
            )
        request_id = str(uuid4())
        first = main.apply_gift_transaction(
            self.stream_id, self.viewer_id, 2, request_id
        )
        retry = main.apply_gift_transaction(
            self.stream_id, self.viewer_id, 2, request_id
        )
        self.assertEqual(first["status"], "success")
        self.assertEqual(retry["status"], "duplicate")
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 50)

    def test_gift_ledger_failure_rolls_back_debit_and_gift_event(self):
        with main.get_connection() as conn:
            conn.execute("""
                CREATE TRIGGER reject_gift_ledger
                BEFORE INSERT ON wallet_transactions
                WHEN NEW.transaction_type = 'gift'
                BEGIN
                    SELECT RAISE(ABORT, 'ledger test failure');
                END
            """)

        with self.assertRaises(sqlite3.IntegrityError):
            main.apply_gift_transaction(
                self.stream_id,
                self.viewer_id,
                2,
                str(uuid4()),
            )
        self.assertEqual(main.get_wallet_balance(self.viewer_id), 100000)
        with main.get_connection() as conn:
            event_count = conn.execute(
                "SELECT COUNT(*) FROM gift_events WHERE stream_id = ?",
                (self.stream_id,)
            ).fetchone()[0]
            transaction_count = conn.execute(
                "SELECT COUNT(*) FROM wallet_transactions WHERE user_id = ?",
                (self.viewer_id,)
            ).fetchone()[0]
        self.assertEqual(event_count, 0)
        self.assertEqual(transaction_count, 0)

    def test_leaderboard_is_per_stream_top_five_stable_and_ends_with_stream(self):
        user_ids = []
        with main.get_connection() as conn:
            for username in ("alpha", "beta", "charlie", "delta", "echo", "foxtrot"):
                user_ids.append(conn.execute(
                    "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                    (username, "not-used")
                ).lastrowid)
        main.initialize_database()

        gift_counts = (5, 5, 4, 3, 2, 1)
        for user_id, count in zip(user_ids, gift_counts):
            for _ in range(count):
                result = main.apply_gift_transaction(
                    self.stream_id,
                    user_id,
                    1,
                    str(uuid4()),
                )
                self.assertEqual(result["status"], "success")
        main.apply_gift_transaction(
            self.other_stream_id,
            self.viewer_id,
            1,
            str(uuid4()),
        )
        main.apply_wallet_topup(user_ids[0], 1000, str(uuid4()))

        leaders = main.get_stream_leaderboard(self.stream_id)
        self.assertEqual(len(leaders), 5)
        self.assertEqual(
            [(entry["username"], entry["total_coins"]) for entry in leaders],
            [
                ("alpha", 50),
                ("beta", 50),
                ("charlie", 40),
                ("delta", 30),
                ("echo", 20),
            ],
        )

        self.client.cookies.set(main.SESSION_COOKIE, self.viewer_token)
        response = self.client.get(
            f"/api/rooms/{self.stream_id}/leaderboard"
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["leaders"]), 5)

        with main.get_connection() as conn:
            conn.execute(
                "UPDATE stream_rooms SET status = 'ended' WHERE id = ?",
                (self.stream_id,)
            )
        ended = self.client.get(
            f"/api/rooms/{self.stream_id}/leaderboard"
        )
        self.assertEqual(ended.status_code, 409)
        self.assertEqual(main.get_stream_leaderboard(self.other_stream_id), [{
            "rank": 1,
            "user_id": self.viewer_id,
            "username": "wallet_viewer",
            "total_coins": 10,
        }])


if __name__ == "__main__":
    unittest.main()
