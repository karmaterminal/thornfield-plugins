"""A local stand-in for a CODE27 device's API (http://HOST:8081/v1/api and /v1/ws/events).

It checks every signed request the way the OpenAPI file's LocalHMAC scheme describes (method, URL-decoded
path, timestamp within 300 s, fresh nonce, payload mode matching the body, SHA-256 of the exact body bytes,
user id, and the session id choosing the key), answers only the operations the plugin uses, and records each
request for the tests. Field names and shapes follow CODE27's OpenAPI file for firmware 1.6.1; the client
credential endpoints follow CODE27's own agent plugin. Standard library only.
"""

import base64
import calendar
import hashlib
import hmac
import json
import socket
import struct
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# The noticeboard's writable fields (POST and PUT /data/user/memos, /data/user/alarm). Each create and replace must
# carry every one of them; anything else the device keeps for itself, and this mock refuses it.
MEMO_REQUIRED = ("title", "body", "memo_type", "schedule_type", "interval_days", "trigger_year", "trigger_month",
                 "trigger_day", "hour", "minute", "timezone", "ringtone")
ALARM_REQUIRED = ("enabled", "label", "tag", "hour", "minute", "repeat_mask", "ringtone", "snooze_minutes",
                  "snooze_enabled", "snooze_max_count")
RINGTONES = ("ringtone_default", "ringtone_soft", "ringtone_nature")
EVENT_KINDS = {"bluetooth_state", "character_model", "chat_history", "chat_turn", "music_audio_route",
               "music_page", "music_playback", "music_source", "music_storage", "music_track_ended"}


class Device:
    """State of one fake device. Tests read and change these fields directly."""

    def __init__(self, pairing_code="123456"):
        self.pairing_code = pairing_code
        self.user_id = "user-test-1"
        self.device_id = "dev-test-1"
        self.name = "Test Codie"
        self.master_secret = "master-" + uuid.uuid4().hex
        self.master_session_id = ""
        self.challenges = {}
        self.clients = {}  # credential id -> secret
        self.nonces = set()
        self.requests = []  # (method, path, headers dict, body bytes)
        self.spoken = []
        self.utterances = {}
        self.turns = {}
        self.slot = 2
        self.lights = {"normalEnabled": True, "musicEnabled": False}
        self.applied = {"projectId": "p-calm", "sourceType": "project", "sourceId": "p-calm", "updatedAt": 1}
        self.screen_on = True
        self.brightness = 70
        self.game_mode = "LIVE"
        self.previews = []
        self.memos = {}
        self.alarms = {}
        self.timezone = "UTC"
        self.proof_secret = None  # set to answer identity proofs with another key
        self.fail = {}  # path -> (status, code): the next request to that path fails
        self.delay = {}  # path -> seconds to wait before answering
        self.ws_events = []  # (kind, data) sent after each subscription
        self.ws_subscriptions = []
        self.ws_close_after_events = False
        self.ws_topic_errors = []  # topics answered with topic_error SERVICE_NOT_READY after every subscribe
        self.ws_ignore_close = False  # never answer a client's close frame, and keep the connection open
        self.ws_connections = 0
        self.lock = threading.Lock()

    # ---- signing ----

    def key_for(self, session_id):
        if session_id:
            if session_id in self.clients:
                return self.clients[session_id]
            if session_id == self.master_session_id:
                return self.master_secret
            return None
        return self.master_secret

    def verify(self, method, raw_path, fields, body):
        """None when the signature holds, else (status, code)."""
        needed = ("sig", "nonce", "timestamp", "payload_mode", "body_hash", "user_id")
        if any(not fields.get(k) for k in needed):
            return 401, "UNAUTHORIZED"
        if fields["user_id"] != self.user_id:
            return 401, "LOCAL_USER_MISMATCH"
        try:
            ts = int(fields["timestamp"])
        except ValueError:
            return 401, "REQUEST_EXPIRED"
        if abs(time.time() - ts) > 300:
            return 401, "REQUEST_EXPIRED"
        nonce = fields["nonce"]
        if len(nonce) > 128 or "|" in nonce or "\n" in nonce:
            return 401, "INVALID_SIGNATURE"
        want_mode = "json" if body else "empty"
        if fields["payload_mode"] != want_mode:
            return 400, "PAYLOAD_MODE_MISMATCH"
        if fields["body_hash"] != hashlib.sha256(body).hexdigest():
            return 400, "INVALID_BODY"
        key = self.key_for(fields.get("session_id", ""))
        if key is None:
            return 401, "LOCAL_SESSION_EXPIRED"
        canonical = "|".join((method, unquote(urlsplit(raw_path).path), fields["timestamp"], nonce,
                              fields["payload_mode"], fields["body_hash"], fields["user_id"]))
        want = hmac.new(key.encode(), canonical.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, fields["sig"]):
            return 401, "INVALID_SIGNATURE"
        with self.lock:
            if nonce in self.nonces:
                return 401, "NONCE_REUSED"
            self.nonces.add(nonce)
        return None

    # ---- the animation query (shape of POST .../animation-bindings action query) ----

    def animation_query(self):
        return {
            "snapshot": {"slot_id": self.slot, "cloth_id": 1, "load_generation": "gen-7", "fingerprint": "fp-model",
                         "ready": True, "compatible": True, "profile": {"revision": "rev-3"}},
            "profile": {"revision": "rev-3", "fingerprint": "fp-profile"},
            "user_generation": "42",
            "catalog_revision": "cat-9",
            "entries": [
                {"animation_id": "101", "name": "Wave", "kind": "builtin", "source_id": "builtin:core", "duration_seconds": 2.5, "contexts": ["idle"]},
                {"animation_id": "102", "name": "Happy Jump", "kind": "builtin", "source_id": "builtin:core", "duration_seconds": 1.8},
                {"animation_id": "103", "name": "Happy Spin", "kind": "dlc", "source_id": "dlc:party", "duration_seconds": 3.0},
                {"animation_id": "900", "name": "Bow", "kind": "user", "source_id": "user:bow-pack", "duration_seconds": 2.0},
            ],
        }


def is_int(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def check_memo(memo, now=None):
    """None when a memo record is acceptable, else (status, code)."""
    if not isinstance(memo, dict):
        return 400, "MEMO_INVALID_BODY"
    extra = set(memo) - set(MEMO_REQUIRED) - {"id", "repeat_mask"}
    missing = [k for k in MEMO_REQUIRED if memo.get(k) is None]
    if extra or missing:
        return 400, "MEMO_INVALID_BODY"
    if memo["memo_type"] not in ("static", "reminder") or memo["schedule_type"] not in ("none", "once_at", "every_n_days", "monthly", "yearly"):
        return 400, "MEMO_INVALID_BODY"
    if not isinstance(memo["title"], str) or not memo["title"].strip() or not isinstance(memo["body"], str):
        return 400, "MEMO_INVALID_BODY"
    if memo["ringtone"] not in RINGTONES or not isinstance(memo["timezone"], str):
        return 400, "MEMO_INVALID_BODY"
    if not is_int(memo["hour"], 0, 23) or not is_int(memo["minute"], 0, 59):
        return 400, "MEMO_TRIGGER_TIME_INVALID"
    if not all(is_int(memo[k], 1, 9999) for k in ("trigger_year", "trigger_month", "trigger_day", "interval_days")):
        return 400, "MEMO_TRIGGER_DATE_INVALID"
    day = memo["trigger_day"]
    if memo["schedule_type"] in ("monthly", "yearly") and 1 <= memo["trigger_month"] <= 12:
        day = min(day, calendar.monthrange(memo["trigger_year"], memo["trigger_month"])[1])  # the device clamps to the month's end
    try:
        zone = ZoneInfo(memo["timezone"])
        when = datetime(memo["trigger_year"], memo["trigger_month"], day, memo["hour"], memo["minute"], tzinfo=zone)
    except (ValueError, KeyError):
        return 400, "MEMO_TRIGGER_DATE_INVALID"
    if memo["memo_type"] == "reminder" and memo["schedule_type"] == "none":
        return 400, "MEMO_INVALID_BODY"
    if memo["schedule_type"] == "once_at" and when.timestamp() <= (now or time.time()):
        return 400, "MEMO_ONCE_AT_MUST_BE_FUTURE"
    return None


def check_alarm(alarm):
    if not isinstance(alarm, dict):
        return 400, "ALARM_INVALID_BODY"
    extra = set(alarm) - set(ALARM_REQUIRED) - {"id"}
    missing = [k for k in ALARM_REQUIRED if alarm.get(k) is None]
    if extra or missing:
        return 400, "ALARM_INVALID_BODY"
    if not isinstance(alarm["enabled"], bool) or not isinstance(alarm["snooze_enabled"], bool):
        return 400, "ALARM_INVALID_BODY"
    if not is_int(alarm["hour"], 0, 23) or not is_int(alarm["minute"], 0, 59) or not is_int(alarm["repeat_mask"], 0, 127):
        return 400, "ALARM_INVALID_BODY"
    if alarm["ringtone"] not in RINGTONES or not isinstance(alarm["label"], str) or not isinstance(alarm["tag"], str):
        return 400, "ALARM_INVALID_BODY"
    if not isinstance(alarm["snooze_minutes"], int) or not isinstance(alarm["snooze_max_count"], int):
        return 400, "ALARM_INVALID_BODY"
    return None


def saved_memo(memo, memo_id, version):
    out = {k: memo[k] for k in MEMO_REQUIRED}
    mask = {"once_at": 0, "every_n_days": 127}.get(memo["schedule_type"], memo.get("repeat_mask", 0))
    fire = 0
    if memo["schedule_type"] == "once_at":
        fire = int(datetime(memo["trigger_year"], memo["trigger_month"], memo["trigger_day"], memo["hour"], memo["minute"],
                            tzinfo=ZoneInfo(memo["timezone"])).timestamp() * 1000)
    out.update({"id": memo_id, "repeat_mask": mask, "content_version": str(version), "create_time": "2027-01-01T00:00:00Z",
                "update_time": f"2027-01-01T00:00:{version:02d}Z", "is_expired": False, "expired_at": "",
                "next_fire_at_ms": fire, "last_fired_at_ms": 0})
    return out


def saved_alarm(alarm, alarm_id):
    out = {k: alarm[k] for k in ALARM_REQUIRED}
    if out["snooze_minutes"] <= 0:
        out["snooze_minutes"] = 10
    if out["snooze_max_count"] <= 0:
        out["snooze_max_count"] = 3
    out.update({"id": alarm_id, "create_time": "2027-01-01T00:00:00Z", "update_time": "2027-01-01T00:00:01Z",
                "next_fire_at_ms": 1798790400000 if alarm["enabled"] else 0, "last_fired_at_ms": 0,
                "snooze_until_ms": 0, "snooze_count": 0})
    return out


def ok(data=None, status=200):
    body = {"success": True}
    if data is not None:
        body["data"] = data
    return status, body


def fail(status, code, message="failed"):
    return status, {"success": False, "code": code, "message": message}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "mockdevice"

    def log_message(self, *args):
        pass

    @property
    def device(self):
        return self.server.device

    def send_json(self, status, body, headers=None):
        raw = b"" if status == 204 else json.dumps(body).encode()
        try:
            self.send_response(status)
            if status != 204:
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the client gave up first (the timeout tests do this on purpose)

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self.websocket()
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_PATCH(self):
        self.dispatch("PATCH")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def dispatch(self, method):
        d = self.device
        body = self.read_body()
        path = urlsplit(self.path).path
        with d.lock:
            d.requests.append((method, self.path, dict(self.headers), body))
        if path in d.delay:
            time.sleep(d.delay[path])
        if path in d.fail:
            status, code = d.fail.pop(path)
            return self.send_json(*fail(status, code))
        unsigned = path.startswith("/v1/api/auth/") and not path.startswith("/v1/api/auth/credentials")
        if not unsigned:
            fields = {k: self.headers.get(h, "") for k, h in (("sig", "X-Local-Sig"), ("nonce", "X-Local-Nonce"),
                      ("timestamp", "X-Local-Timestamp"), ("payload_mode", "X-Local-Payload-Mode"),
                      ("body_hash", "X-Local-Body-Hash"), ("user_id", "X-Local-User-Id"), ("session_id", "X-Local-Session-Id"))}
            refusal = d.verify(method, self.path, fields, body)
            if refusal:
                return self.send_json(*fail(*refusal))
            self.session_id = fields["session_id"]
        try:
            payload = json.loads(body) if body else None
        except ValueError:
            return self.send_json(*fail(400, "INVALID_BODY"))
        if body and self.headers.get("Content-Type") != "application/json":
            return self.send_json(*fail(415, "UNSUPPORTED_MEDIA_TYPE"))
        result = self.route(method, path, parse_qs(urlsplit(self.path).query), payload)
        if result is None:
            return self.send_json(*fail(404, "NOT_FOUND", f"no route {method} {path}"))
        if result == "redirect":
            self.send_response(302)
            self.send_header("Location", "/v1/api/data/user/system")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_json(*result)

    def route(self, method, path, query, body):  # noqa: C901 - one table of routes
        d = self.device
        key = (method, path)
        if key == ("GET", "/v1/api/auth/ping"):
            return ok({"ok": True})
        if key == ("GET", "/v1/api/auth/bootstrap"):
            return ok({"user_id": d.user_id, "device_logged_in": True, "language": "en", "ai_language": "en"})
        if key == ("POST", "/v1/api/auth/pair/request"):
            challenge = "ch-" + uuid.uuid4().hex[:12]
            d.challenges[challenge] = time.time() + 300
            return ok({"challenge_id": challenge, "expires_at_ms": int((time.time() + 300) * 1000)})
        if key == ("POST", "/v1/api/auth/pair/confirm"):
            challenge = (body or {}).get("challenge_id")
            if challenge not in d.challenges:
                return fail(400, "PAIRING_CODE_EXPIRED")
            if (body or {}).get("pairing_code") != d.pairing_code:
                return fail(400, "INVALID_CODE")
            scope = (body or {}).get("auth_scope", "permanent")
            if scope not in ("session", "permanent"):
                return fail(400, "INVALID_AUTH_SCOPE")
            del d.challenges[challenge]
            d.master_session_id = "sess-" + uuid.uuid4().hex[:8] if scope == "session" else ""
            return ok({"device_id": d.device_id, "name": d.name, "local_secret": d.master_secret,
                       "local_session_id": d.master_session_id, "auth_scope": scope, "version": "1.6.1",
                       "local_session_expires_at_ms": int((time.time() + 43200) * 1000) if scope == "session" else 0})
        if key == ("POST", "/v1/api/auth/pair/cancel"):
            d.challenges.pop((body or {}).get("challenge_id"), None)
            return ok({})
        if key == ("POST", "/v1/api/auth/credentials"):
            if self.session_id:
                return fail(403, "MASTER_CREDENTIAL_REQUIRED")
            cid = "cred-" + uuid.uuid4().hex[:10]
            d.clients[cid] = "client-" + uuid.uuid4().hex
            return ok({"id": cid, "secret": d.clients[cid], "label": (body or {}).get("label")})
        if method == "DELETE" and path.startswith("/v1/api/auth/credentials/"):
            cid = unquote(path.rsplit("/", 1)[1])
            if d.clients.pop(cid, None) is None:
                return fail(404, "NOT_FOUND")
            return 204, None
        if key == ("GET", "/v1/api/data/user/device-proof"):
            challenge = query.get("challenge", [""])[0]
            secret = d.proof_secret or d.key_for(self.session_id)
            proof = hmac.new(secret.encode(), f"codie-device-proof|v1|http|{challenge}".encode(), hashlib.sha256).hexdigest()
            return ok({"proof": proof})
        if key == ("GET", "/v1/api/data/user/redirect"):
            return "redirect"
        if key == ("GET", "/v1/api/data/user/system"):
            return ok({"build_type": "release", "feature_tag": "test", "language": "en", "ai_language": "en",
                       "timezone": d.timezone, "capabilities": {"lab.custom_animations": False}, "username": "someone",
                       "user_id": d.user_id, "machine_id": "machine-1", "local_ip": "127.0.0.1"})
        if key == ("GET", "/v1/api/data/user/slot"):
            return ok({"slot_number": d.slot, "selected_cloth": 1, "version": f"{d.slot}:1"})
        if key == ("GET", "/v1/api/data/user/conversation/state"):
            return ok({"state": "Idle", "updated_at_ms": 1})
        if key == ("GET", "/v1/api/data/user/device/state"):
            return ok({"locked": False, "screen_on": d.screen_on, "conversation_blocked": False, "game_mode": d.game_mode, "sub_mode": ""})
        if key == ("GET", "/v1/api/data/user/ai/backend"):
            return ok({"active_state": "Idle", "backend": "cloud", "architecture": "chained"})
        if key == ("POST", "/v1/api/data/user/agent/results"):
            text = (body or {}).get("text", "")
            if not 1 <= len(text.strip()) <= 200:
                return fail(400, "INVALID_INPUT")
            d.spoken.append(("queue", text))
            return ok(status=202)
        if key == ("POST", "/v1/api/data/user/tts/utterances"):
            b = body or {}
            if set(b) - {"request_id", "slot", "text"}:
                return fail(400, "INVALID_BODY")
            try:
                uuid.UUID(b.get("request_id", ""))
            except ValueError:
                return fail(400, "INVALID_INPUT")
            if b.get("slot") != d.slot:
                return fail(409, "SLOT_MISMATCH")
            uid = "utt-" + uuid.uuid4().hex[:8]
            d.utterances[uid] = {"utterance_id": uid, "request_id": b["request_id"], "slot": d.slot, "text": b["text"], "state": "queued", "error": None, "version": 1}
            d.spoken.append(("now", b["text"]))
            return ok(dict(d.utterances[uid]), status=202)
        if path.startswith("/v1/api/data/user/tts/utterances/"):
            rest = path[len("/v1/api/data/user/tts/utterances/"):].split("/")
            task = d.utterances.get(unquote(rest[0]))
            if not task:
                return fail(404, "TURN_NOT_FOUND")
            if method == "POST" and rest[1:] == ["cancel"]:
                task["state"] = "cancelled"
                return ok(dict(task))
            if method == "GET" and len(rest) == 1:
                task["state"] = {"queued": "playing", "playing": "completed"}.get(task["state"], task["state"])
                return ok(dict(task))
            return None
        if key == ("POST", "/v1/api/data/user/chat/turns"):
            b = body or {}
            if set(b) - {"request_id", "slot", "input", "output", "retention", "tools", "interrupt"}:
                return fail(400, "INVALID_BODY")
            if b.get("slot") != d.slot:
                return fail(409, "SLOT_MISMATCH")
            tid = "turn-" + uuid.uuid4().hex[:8]
            d.turns[tid] = {"turn_id": tid, "state": "queued", "request": b, "assistant_text": "", "error": None}
            return ok({"turn_id": tid, "state": "queued"}, status=202)
        if method == "GET" and path.startswith("/v1/api/data/user/chat/turns/"):
            turn = d.turns.get(unquote(path.rsplit("/", 1)[1]))
            if not turn:
                return fail(404, "TURN_NOT_FOUND")
            turn["state"] = {"queued": "thinking", "thinking": "completed"}.get(turn["state"], turn["state"])
            if turn["state"] == "completed":
                turn["assistant_text"] = "echo: " + turn["request"]["input"]["text"]
            return ok({k: turn[k] for k in ("turn_id", "state", "assistant_text", "error")})
        if key == ("POST", "/v1/api/data/user/character/model/animation-bindings"):
            action = (body or {}).get("action")
            if action == "query":
                return ok(d.animation_query())
            if action == "preview":
                q = d.animation_query()
                want = {"slot_id": q["snapshot"]["slot_id"], "cloth_id": 1, "load_generation": "gen-7", "fingerprint": "fp-model",
                        "revision": "rev-3", "expected_user_generation": "42"}
                for k, v in want.items():
                    if body.get(k) != v:
                        return fail(409, "STALE_REVISION", f"{k} is {body.get(k)!r}")
                item = body.get("item") or {}
                if not any(e["animation_id"] == item.get("animation_id") and e["source_id"] == item.get("source_id") for e in q["entries"]):
                    return fail(400, "INVALID_INPUT")
                d.previews.append(item)
                return ok({"applied": True})
            return fail(400, "INVALID_INPUT")
        if key == ("GET", "/v1/api/data/user/light-master-switch"):
            return ok(dict(d.lights, enabled=d.lights["normalEnabled"]))
        if key == ("POST", "/v1/api/data/user/light-master-switch"):
            b = body or {}
            if not any(k in b for k in ("enabled", "normalEnabled", "musicEnabled")):
                return fail(400, "INVALID_INPUT")
            before = dict(d.lights)
            if "normalEnabled" in b:
                d.lights["normalEnabled"] = b["normalEnabled"]
            elif "enabled" in b:
                d.lights["normalEnabled"] = b["enabled"]
            if "musicEnabled" in b:
                d.lights["musicEnabled"] = b["musicEnabled"]
            return ok(dict(d.lights, changed=before != d.lights))
        if key == ("GET", "/v1/api/data/user/light-projects"):
            return ok([{"id": "p-calm", "name": "Calm", "mode": "normal", "durationMs": 4000, "ledCount": 17},
                       {"id": "p-party", "name": "Party", "mode": "reactive", "durationMs": 8000, "ledCount": 17}])
        if key == ("GET", "/v1/api/data/user/light-projects/applied"):
            return ok(dict(d.applied))
        if method == "POST" and path.startswith("/v1/api/data/user/light-projects/") and path.endswith("/apply"):
            pid = unquote(path.split("/")[-2])
            if pid not in ("p-calm", "p-party"):
                return fail(404, "NOT_FOUND")
            d.applied = {"projectId": pid, "sourceType": "project", "sourceId": pid, "updatedAt": 2}
            return ok({"durationMs": 8000, "entries": [{"encodedFrames": [[1, 2, 3]] * 50}], "compileReport": {"degradedEntryCount": 0, "totalEntries": 1}})
        if key == ("GET", "/v1/api/data/user/device/screen"):
            return ok({"on": d.screen_on})
        if key == ("PUT", "/v1/api/data/user/device/screen"):
            if not isinstance((body or {}).get("on"), bool):
                return fail(400, "INVALID_INPUT")
            d.screen_on = body["on"]
            return ok({"on": d.screen_on, "applied": True, "command_sent": True})
        if key == ("GET", "/v1/api/data/user/device/brightness"):
            return ok({"level": d.brightness, "writable": True})
        if key == ("PUT", "/v1/api/data/user/device/brightness"):
            level = (body or {}).get("level")
            if not isinstance(level, int) or not 0 <= level <= 100:
                return fail(400, "INVALID_INPUT")
            d.brightness = level
            return ok({"level": level, "saved": True, "applied": True})
        if key == ("PUT", "/v1/api/data/user/device/mode"):
            mode = (body or {}).get("game_mode")
            if mode not in ("LIVE", "MUSIC"):
                return fail(400, "INVALID_INPUT")
            d.game_mode = mode
            return ok({"game_mode": mode, "render_confirmed": False})
        if key == ("GET", "/v1/api/data/user/tool-integrations"):
            return ok([])
        board = self.board(method, path, body)
        if board is not None:
            return board
        return None

    # ---- the noticeboard: /data/user/memos and /data/user/alarm ----

    def board(self, method, path, body):  # noqa: C901 - one table of routes
        d = self.device
        memos = "/v1/api/data/user/memos"
        alarms = "/v1/api/data/user/alarm"
        if (method, path) == ("GET", memos):
            return ok(list(d.memos.values()))
        if (method, path) == ("POST", memos):
            if not isinstance(body, dict) or set(body) != {"memo"}:
                return fail(400, "MEMO_INVALID_BODY")
            refusal = check_memo(body["memo"])
            if refusal:
                return fail(*refusal)
            memo_id = body["memo"].get("id") or "memo-" + uuid.uuid4().hex[:8]
            if memo_id in d.memos:
                return fail(409, "CONFLICT")
            d.memos[memo_id] = saved_memo(body["memo"], memo_id, 1)
            return ok(dict(d.memos[memo_id]))
        if path.startswith(memos + "/"):
            memo_id = unquote(path[len(memos) + 1:])
            current = d.memos.get(memo_id)
            if current is None:
                return fail(404, "MEMO_NOT_FOUND")
            if method == "GET":
                return ok(dict(current))
            if method == "DELETE":
                del d.memos[memo_id]
                return ok()
            if method == "PUT":
                if not isinstance(body, dict) or set(body) != {"memo"}:
                    return fail(400, "MEMO_INVALID_BODY")
                if body["memo"].get("id", memo_id) != memo_id:
                    return fail(400, "MEMO_INVALID_BODY")
                refusal = check_memo(body["memo"])
                if refusal:
                    return fail(*refusal)
                d.memos[memo_id] = saved_memo(body["memo"], memo_id, int(current["content_version"]) + 1)
                return ok(dict(d.memos[memo_id]))
            return None
        if (method, path) == ("GET", alarms + "/list"):
            return ok(list(d.alarms.values()))
        if (method, path) == ("POST", alarms):
            if not isinstance(body, dict) or set(body) != {"alarm"}:
                return fail(400, "ALARM_INVALID_BODY")
            refusal = check_alarm(body["alarm"])
            if refusal:
                return fail(*refusal)
            new = body["alarm"]
            if any(a["hour"] == new["hour"] and a["minute"] == new["minute"] and a["repeat_mask"] == new["repeat_mask"] for a in d.alarms.values()):
                return fail(409, "ALARM_DUPLICATE_TIME")
            alarm_id = new.get("id") or "alarm-" + uuid.uuid4().hex[:8]
            if alarm_id in d.alarms:
                return fail(409, "ALARM_ALREADY_EXISTS")
            d.alarms[alarm_id] = saved_alarm(new, alarm_id)
            return ok(dict(d.alarms[alarm_id]))
        if path.startswith(alarms + "/"):
            alarm_id = unquote(path[len(alarms) + 1:])
            current = d.alarms.get(alarm_id)
            if current is None:
                return fail(404, "ALARM_NOT_FOUND")
            if method == "GET":
                return ok(dict(current))
            if method == "DELETE":
                del d.alarms[alarm_id]
                return ok()
            if method == "PATCH":
                if not isinstance(body, dict) or set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
                    return fail(400, "ALARM_INVALID_BODY")
                current["enabled"] = body["enabled"]
                return ok(dict(current))
            if method == "PUT":
                if not isinstance(body, dict) or set(body) != {"alarm"} or body["alarm"].get("id", alarm_id) != alarm_id:
                    return fail(400, "ALARM_INVALID_BODY")
                refusal = check_alarm(body["alarm"])
                if refusal:
                    return fail(*refusal)
                d.alarms[alarm_id] = saved_alarm(body["alarm"], alarm_id)
                return ok(dict(d.alarms[alarm_id]))
        return None

    # ---- /v1/ws/events ----

    def websocket(self):
        d = self.device
        split = urlsplit(self.path)
        with d.lock:
            d.requests.append(("GET", self.path, dict(self.headers), b""))
        if split.path != "/v1/ws/events":
            return self.send_json(*fail(404, "NOT_FOUND"))
        q = {k: v[0] for k, v in parse_qs(split.query).items()}
        fields = {"sig": q.get("sig", ""), "nonce": q.get("nonce", ""), "timestamp": q.get("timestamp", ""),
                  "payload_mode": q.get("payload_mode", ""), "body_hash": q.get("body_hash", ""),
                  "user_id": q.get("user_id", ""), "session_id": q.get("session_id", "")}
        refusal = d.verify("GET", split.path, fields, b"")
        if refusal:
            return self.send_json(*fail(*refusal))
        accept = base64.b64encode(hashlib.sha1((self.headers["Sec-WebSocket-Key"] + WS_GUID).encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.wfile.flush()
        with d.lock:
            d.ws_connections += 1
        self.close_connection = True
        conn = self.connection
        conn.settimeout(0.2)
        send = lambda obj: conn.sendall(ws_frame(json.dumps(obj).encode()))  # noqa: E731
        send({"type": "ready", "data": {"protocol_version": "v1"}})
        buffer = b""
        while not self.server.stopping:
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while True:
                frame, buffer = ws_parse(buffer)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 8:
                    if d.ws_ignore_close:
                        continue
                    try:
                        conn.sendall(ws_frame(payload[:2], opcode=8))
                    except OSError:
                        pass
                    return
                if opcode == 9:
                    conn.sendall(ws_frame(payload, opcode=10))
                    continue
                if opcode != 1:
                    continue
                message = json.loads(payload)
                if message.get("type") != "subscribe":
                    continue
                names = (message.get("data") or {}).get("events")
                if not isinstance(names, list) or any(n not in EVENT_KINDS for n in names):
                    send({"type": "result", "request_id": message.get("request_id"), "success": False, "code": "INVALID_EVENT"})
                    continue
                with d.lock:
                    d.ws_subscriptions.append(list(names))
                send({"type": "result", "request_id": message.get("request_id"), "success": True, "data": {"events": names}})
                for kind, data in list(d.ws_events):
                    if kind in names:
                        send({"type": kind, "data": data})
                # The device answers each topic that isn't ready yet with its own topic_error; resubscribing retries.
                for name in names:
                    if name in d.ws_topic_errors:
                        send({"type": "topic_error", "data": {"event": name, "code": "SERVICE_NOT_READY"}})
                if d.ws_close_after_events:
                    conn.sendall(ws_frame(struct.pack("!H", 1001), opcode=8))
                    return


def ws_frame(payload, opcode=1):
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + struct.pack("!H", n)
    else:
        head += bytes([127]) + struct.pack("!Q", n)
    return head + payload


def ws_parse(buffer):
    """One client frame (masked) from the buffer: ((opcode, payload), rest) or (None, buffer)."""
    if len(buffer) < 2:
        return None, buffer
    opcode = buffer[0] & 0x0F
    masked = buffer[1] & 0x80
    n = buffer[1] & 0x7F
    i = 2
    if n == 126:
        if len(buffer) < 4:
            return None, buffer
        n = struct.unpack("!H", buffer[2:4])[0]
        i = 4
    elif n == 127:
        if len(buffer) < 10:
            return None, buffer
        n = struct.unpack("!Q", buffer[2:10])[0]
        i = 10
    mask = b""
    if masked:
        if len(buffer) < i + 4:
            return None, buffer
        mask = buffer[i:i + 4]
        i += 4
    if len(buffer) < i + n:
        return None, buffer
    payload = buffer[i:i + n]
    if masked:
        payload = bytes(b ^ mask[j % 4] for j, b in enumerate(payload))
    return (opcode, payload), buffer[i + n:]


class MockServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, device=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.device = device or Device()
        self.stopping = False
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)

    @property
    def port(self):
        return self.server_address[1]

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.stopping = True
        self.shutdown()
        self.server_close()
