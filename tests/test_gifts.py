from contextlib import contextmanager
from pathlib import Path
import secrets
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import main


AJAX_HEADERS = {"X-Requested-With": "XMLHttpRequest"}
WS_HEADERS = {"origin": "http://testserver"}


class GiftSystemTests(unittest.TestCase):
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
        main.connection_manager.gift_times.clear()
        main.connection_manager.connections.clear()
        main.connection_manager.stream_by_connection.clear()
        main.connection_manager.session_by_connection.clear()
        main.connection_manager.user_by_connection.clear()
        with main.get_connection() as conn:
            self.host_id = conn.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                ("gift_host", "not-used")
            ).lastrowid
            self.viewer_id = conn.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                ("gift_viewer", "not-used")
            ).lastrowid
            self.other_id = conn.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                ("gift_other", "not-used")
            ).lastrowid
            self.live_stream_id = conn.execute("""
                INSERT INTO stream_rooms
                    (livekit_room_name, title, host_user_id, status, created_at)
                VALUES (?, ?, ?, 'live', ?)
            """, ("gift-live", "Gift test stream", self.host_id, int(time.time()))).lastrowid
            self.other_stream_id = conn.execute("""
                INSERT INTO stream_rooms
                    (livekit_room_name, title, host_user_id, status, created_at)
                VALUES (?, ?, ?, 'live', ?)
            """, ("gift-other", "Other stream", self.host_id, int(time.time()))).lastrowid
            self.created_stream_id = conn.execute("""
                INSERT INTO stream_rooms
                    (livekit_room_name, title, host_user_id, status, created_at)
                VALUES (?, ?, ?, 'created', ?)
            """, ("gift-created", "Not live yet", self.host_id, int(time.time()))).lastrowid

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

    @contextmanager
    def websocket(self, token, stream_id):
        self.client.cookies.set(main.SESSION_COOKIE, token)
        with self.client.websocket_connect(
            f"/ws/streams/{stream_id}",
            headers=WS_HEADERS,
        ) as socket:
            yield socket

    def test_catalog_is_authenticated_and_has_ten_unique_gifts(self):
        self.client.cookies.delete(main.SESSION_COOKIE)
        self.assertEqual(self.client.get("/api/gifts").status_code, 401)

        self.client.cookies.set(main.SESSION_COOKIE, self.viewer_token)
        response = self.client.get("/api/gifts")
        self.assertEqual(response.status_code, 200, response.text)
        gifts = response.json()
        self.assertEqual(len(gifts), 10)
        self.assertEqual([gift["id"] for gift in gifts], list(range(1, 11)))
        self.assertEqual(gifts[1]["name"], "Rose")
        self.assertEqual(gifts[1]["display_price"], 50)
        self.assertEqual(len({gift["name"] for gift in gifts}), 10)

    def test_gift_is_authenticated_validated_persisted_and_room_scoped(self):
        self.client.cookies.delete(main.SESSION_COOKIE)
        with self.assertRaises(WebSocketDisconnect) as error:
            with self.client.websocket_connect(
                f"/ws/streams/{self.live_stream_id}",
                headers=WS_HEADERS,
            ):
                pass
        self.assertEqual(error.exception.code, 4401)

        with (
            self.websocket(self.host_token, self.live_stream_id) as host,
            self.websocket(self.viewer_token, self.live_stream_id) as viewer,
            self.websocket(self.other_token, self.other_stream_id) as other,
        ):
            host.send_json({
                "type": "gift.send",
                "data": {"gift_id": 2},
            })
            self_gift_error = host.receive_json()
            self.assertEqual(self_gift_error["type"], "error")
            self.assertEqual(self_gift_error["code"], "host_cannot_gift")

            viewer.send_json({
                "type": "gift.send",
                "data": {
                    "gift_id": 2,
                    "sender_id": self.host_id,
                    "sender_name": "forged_user",
                },
            })
            host_event = host.receive_json()
            viewer_event = viewer.receive_json()
            self.assertEqual(host_event, viewer_event)
            self.assertEqual(host_event["type"], "gift.received")
            self.assertEqual(host_event["data"]["sender_id"], self.viewer_id)
            self.assertEqual(host_event["data"]["sender_name"], "gift_viewer")
            self.assertEqual(host_event["data"]["gift_name"], "Rose")
            self.assertEqual(host_event["data"]["gift_icon"], "🌹")
            self.assertEqual(host_event["data"]["stream_id"], self.live_stream_id)
            self.assertTrue(host_event["data"]["event_id"])
            self.assertEqual(host.receive_json()["type"], "gift.leaderboard")
            self.assertEqual(viewer.receive_json()["type"], "gift.leaderboard")
            self.assertEqual(viewer.receive_json()["type"], "wallet.balance")

            other.send_json({
                "type": "gift.send",
                "data": {"gift_id": 1},
            })
            other_event = other.receive_json()
            self.assertEqual(other_event["type"], "gift.received")
            self.assertEqual(other_event["data"]["stream_id"], self.other_stream_id)
            self.assertEqual(other.receive_json()["type"], "gift.leaderboard")
            self.assertEqual(other.receive_json()["type"], "wallet.balance")
            with main.get_connection() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM gift_events WHERE stream_id = ?",
                    (self.live_stream_id,)
                ).fetchone()[0]
            self.assertEqual(count, 1)

    def test_invalid_or_ended_gift_and_duplicate_request_are_rejected(self):
        with self.websocket(self.viewer_token, self.live_stream_id) as socket:
            socket.send_json({
                "type": "gift.send",
                "data": {"gift_id": 999},
            })
            self.assertEqual(socket.receive_json()["code"], "invalid_gift")

            request_id = str(uuid4())
            payload = {
                "type": "gift.send",
                "data": {"gift_id": 1, "request_id": request_id},
            }
            socket.send_json(payload)
            first = socket.receive_json()
            self.assertEqual(first["type"], "gift.received")
            socket.send_json(payload)
            with main.get_connection() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM gift_events WHERE sender_id = ?",
                    (self.viewer_id,)
                ).fetchone()[0]
            self.assertEqual(count, 1)

        with self.assertRaises(WebSocketDisconnect) as error:
            with self.websocket(self.viewer_token, self.created_stream_id):
                pass
        self.assertEqual(error.exception.code, 4409)

    def test_gift_rate_limit_is_bounded_and_stream_end_rejects_later_events(self):
        with self.websocket(self.viewer_token, self.live_stream_id) as socket:
            socket.send_json({"type": "gift.send", "data": {"gift_id": 1}})
            self.assertEqual(socket.receive_json()["type"], "gift.received")
            self.assertEqual(socket.receive_json()["type"], "gift.leaderboard")
            self.assertEqual(socket.receive_json()["type"], "wallet.balance")
            socket.send_json({"type": "gift.send", "data": {"gift_id": 2}})
            self.assertEqual(socket.receive_json()["code"], "rate_limited")

            with main.get_connection() as conn:
                conn.execute(
                    "UPDATE stream_rooms SET status = 'ended' WHERE id = ?",
                    (self.live_stream_id,)
                )
            socket.send_json({"type": "gift.send", "data": {"gift_id": 3}})
            with self.assertRaises(WebSocketDisconnect) as error:
                socket.receive_json()
            self.assertEqual(error.exception.code, 4409)

        with main.get_connection() as conn:
            count = conn.execute("SELECT COUNT(*) FROM gift_events").fetchone()[0]
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
