"""Drive the real code27-companion CLI and MCP server (node) against a local mock device (mockdevice.py).

CODE27_TEST_SCRIPT runs the same tests against another copy of scripts/code27; test_guard_mutations.py uses it
to show that each guard's test fails once the guard is removed.
"""

import http.server
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mockdevice  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "code27-companion")
SCRIPT = os.environ.get("CODE27_TEST_SCRIPT") or os.path.join(PLUGIN, "skills", "code27-companion", "scripts", "code27")
NODE = shutil.which("node")

# Shaped like credentials, built at run time so the repository's credential scan never sees one.
FAKE_GH_TOKEN = "gh" + "p_" + "A1b2C3d4" * 5
FAKE_AWS_KEY = "AK" + "IA" + "ABCDEFGHIJKLMNOP"


def setUpModule():
    if not NODE:
        if os.environ.get("CI"):
            raise RuntimeError("node is required for the code27-companion tests")
        raise unittest.SkipTest("node not found")


def wait_for(predicate, timeout=10.0, step=0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="code27-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.server = mockdevice.MockServer().start()
        self.addCleanup(self.server.stop)
        self.device = self.server.device
        self.home = os.path.join(self.tmp, "home")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CODE27_")}
        self.env.update({"CODE27_HOME": self.home, "CODE27_TIMEOUT_MS": "3000"})
        self.ok("add", "lounge", "127.0.0.1", "--port", str(self.server.port))

    # ---- running the CLI ----

    def run_cli(self, *args, stdin_text=None, timeout=30):
        return subprocess.run([NODE, SCRIPT, *args], input=stdin_text, stdin=None if stdin_text is not None else subprocess.DEVNULL,
                              capture_output=True, text=True, env=self.env, timeout=timeout)

    def ok(self, *args, **kw):
        proc = self.run_cli(*args, **kw)
        self.assertEqual(proc.returncode, 0, f"code27 {' '.join(args)} failed ({proc.returncode}): {proc.stderr}")
        return json.loads(proc.stdout)

    def fails(self, *args, code=1, **kw):
        proc = self.run_cli(*args, **kw)
        self.assertEqual(proc.returncode, code, f"code27 {' '.join(args)}: expected exit {code}, got {proc.returncode}: {proc.stdout} {proc.stderr}")
        return proc.stderr

    def pair(self, *confirm_flags):
        begun = self.ok("pair", "lounge")
        self.assertIn("next", begun)
        return self.ok("pair", "lounge", "--code", self.device.pairing_code, *confirm_flags)

    @property
    def cred_file(self):
        return os.path.join(self.home, "credentials", "lounge.json")

    def cred(self):
        with open(self.cred_file) as fh:
            return json.load(fh)

    def paths_seen(self):
        return [(m, p.split("?")[0]) for m, p, _h, _b in self.device.requests]

    def all_files_text(self):
        out = []
        for base, _dirs, files in os.walk(self.home):
            for name in files:
                with open(os.path.join(base, name), errors="replace") as fh:
                    out.append(fh.read())
        return "\n".join(out)


class Devices(Case):
    def test_add_list_default_remove(self):
        self.ok("add", "study", "study.local")
        listed = self.ok("devices")
        self.assertEqual(listed["default"], "lounge")
        self.assertEqual([d["name"] for d in listed["devices"]], ["lounge", "study"])
        self.assertEqual({d["pairing"] for d in listed["devices"]}, {"not paired"})
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.home, "devices.json")).st_mode), 0o600)
        self.assertEqual(self.ok("default", "study")["default"], "study")
        self.ok("remove", "study")
        self.assertNotIn("study", [d["name"] for d in self.ok("devices")["devices"]])

    def test_bad_entries_refused(self):
        self.assertIn("invalid device name", self.fails("add", "Lounge!", "127.0.0.1"))
        self.assertIn("invalid host", self.fails("add", "x", "http://192.0.2.10:8081"))
        self.assertIn("invalid port", self.fails("add", "x", "192.0.2.10", "--port", "70000"))
        self.assertIn("unknown option", self.fails("devices", "--nope", code=2))

    def test_device_must_be_named_when_no_default(self):
        with open(os.path.join(self.home, "devices.json"), "w") as fh:
            json.dump({"devices": [{"name": "a", "host": "127.0.0.1"}, {"name": "b", "host": "127.0.0.1"}]}, fh)
        self.assertIn("name a device", self.fails("say", "hi"))


class Pairing(Case):
    def test_pair_issues_client_credential_and_drops_master(self):
        result = self.pair()
        self.assertEqual(result["kind"], "client")
        self.assertEqual(stat.S_IMODE(os.stat(self.cred_file).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.cred_file)).st_mode), 0o700)
        cred = self.cred()
        self.assertEqual(cred["kind"], "client")
        self.assertIn(cred["credential_id"], self.device.clients)
        self.assertEqual(self.device.clients[cred["credential_id"]], cred["secret"])
        self.assertNotIn(self.device.master_secret, self.all_files_text())
        self.assertFalse(os.path.exists(os.path.join(self.home, "credentials", "lounge.pairing.json")))
        # The credential was issued by a request signed with the master secret, without a session id.
        issued = [r for r in self.device.requests if r[1] == "/v1/api/auth/credentials"]
        self.assertEqual(len(issued), 1)
        self.assertNotIn("X-Local-Session-Id", issued[0][2])

    def test_outputs_never_carry_a_secret(self):
        texts = []
        for args in (("pair", "lounge"), ("pair", "lounge", "--code", self.device.pairing_code), ("status",), ("devices",)):
            proc = self.run_cli(*args)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            texts.append(proc.stdout + proc.stderr)
        secret = self.cred()["secret"]
        for text in texts:
            self.assertNotIn(secret, text)
            self.assertNotIn(self.device.master_secret, text)

    def test_wrong_code_then_right_code(self):
        self.ok("pair", "lounge")
        self.assertIn("INVALID_CODE", self.fails("pair", "lounge", "--code", "000000"))
        self.assertTrue(os.path.exists(os.path.join(self.home, "credentials", "lounge.pairing.json")))
        self.assertEqual(self.ok("pair", "lounge", "--code", self.device.pairing_code)["paired"], True)

    def test_code_shape_and_expiry(self):
        self.ok("pair", "lounge")
        self.assertIn("six digits", self.fails("pair", "lounge", "--code", "12ab56"))
        pending = os.path.join(self.home, "credentials", "lounge.pairing.json")
        with open(pending) as fh:
            doc = json.load(fh)
        doc["expires_at_ms"] = int(time.time() * 1000) - 1000
        with open(pending, "w") as fh:
            json.dump(doc, fh)
        self.assertIn("expired", self.fails("pair", "lounge", "--code", self.device.pairing_code))
        self.assertFalse(os.path.exists(pending))

    def test_interactive_pairing_reads_the_code(self):
        # Not a terminal, so the CLI begins and explains; a second call confirms. (A terminal would prompt.)
        begun = self.ok("pair", "lounge")
        self.assertIn("--code NNNNNN", begun["next"])

    def test_master_pairing_keeps_session_id(self):
        result = self.pair("--master", "--scope", "session")
        self.assertEqual(result["kind"], "master")
        cred = self.cred()
        self.assertEqual(cred["secret"], self.device.master_secret)
        self.assertTrue(cred["session_id"].startswith("sess-"))
        self.ok("say", "hello")
        say = [r for r in self.device.requests if r[1] == "/v1/api/data/user/agent/results"][-1]
        self.assertEqual(say[2].get("X-Local-Session-Id"), cred["session_id"])

    def test_scope_needs_master(self):
        self.ok("pair", "lounge")
        self.assertIn("only with --master", self.fails("pair", "lounge", "--code", "123456", "--scope", "session"))

    def test_cancel(self):
        self.ok("pair", "lounge")
        self.assertTrue(self.ok("pair", "lounge", "--cancel")["cancelled"])
        self.assertEqual(self.device.challenges, {})

    def test_unpair_revokes(self):
        self.pair()
        cid = self.cred()["credential_id"]
        result = self.ok("unpair", "lounge")
        self.assertTrue(result["revoked"])
        self.assertNotIn(cid, self.device.clients)
        self.assertFalse(os.path.exists(self.cred_file))

    def test_unpair_keeps_file_when_revoke_fails_unless_forced(self):
        self.pair()
        cid = self.cred()["credential_id"]
        self.device.fail[f"/v1/api/auth/credentials/{cid}"] = (503, "SERVICE_NOT_READY")
        self.assertIn("--force", self.fails("unpair", "lounge"))
        self.assertTrue(os.path.exists(self.cred_file))
        self.device.fail[f"/v1/api/auth/credentials/{cid}"] = (503, "SERVICE_NOT_READY")
        result = self.ok("unpair", "lounge", "--force")
        self.assertFalse(result["revoked"])
        self.assertFalse(os.path.exists(self.cred_file))


class Signing(Case):
    def setUp(self):
        super().setUp()
        self.pair()

    def test_status_uses_signed_requests_and_proves_identity(self):
        status = self.ok("status")
        self.assertTrue(status["reachable"])
        self.assertEqual(status["pairing"], "paired")
        self.assertEqual(status["identity"], "proven")
        self.assertEqual(status["conversation"]["state"], "Idle")
        self.assertEqual(status["character"]["slot_number"], 2)
        self.assertNotIn("username", status["system"])
        self.assertNotIn("user_id", status["system"])
        gets = [r for r in self.device.requests if r[0] == "GET" and r[1].startswith("/v1/api/data/")]
        self.assertTrue(gets)
        for _m, _p, headers, _b in gets:
            self.assertEqual(headers["X-Local-Payload-Mode"], "empty")
            self.assertEqual(headers["X-Local-Session-Id"], self.cred()["credential_id"])

    def test_identity_mismatch_is_reported(self):
        # A device that answers the identity proof with a key other than this pairing's.
        self.device.proof_secret = "someone-else"
        self.assertEqual(self.ok("status")["identity"], "MISMATCH")

    def test_tampered_secret_is_refused_by_the_device(self):
        cred = self.cred()
        cred["secret"] = "not-the-secret"
        with open(self.cred_file, "w") as fh:
            json.dump(cred, fh)
        self.assertIn("INVALID_SIGNATURE", self.fails("say", "hello"))

    def test_unsafe_credential_file_refused(self):
        os.chmod(self.cred_file, 0o644)
        self.assertIn("unsafe credential file", self.fails("say", "hello"))
        os.chmod(self.cred_file, 0o600)
        link = os.path.join(self.tmp, "elsewhere.json")
        shutil.move(self.cred_file, link)
        os.symlink(link, self.cred_file)
        self.assertIn("unsafe or unreadable credential", self.fails("say", "hello"))

    def test_expired_pairing_hint(self):
        self.device.fail["/v1/api/data/user/slot"] = (401, "LOCAL_SESSION_EXPIRED")
        err = self.fails("say", "--now", "hello")
        self.assertIn("LOCAL_SESSION_EXPIRED", err)
        self.assertIn("pair again", err)

    def test_redirect_refused(self):
        err = self.fails("read", "/data/user/redirect")
        self.assertIn("redirect refused", err)
        self.assertNotIn(("GET", "/v1/api/data/user/system"), self.paths_seen())

    def test_timeout(self):
        self.env["CODE27_TIMEOUT_MS"] = "600"
        self.device.delay["/v1/api/data/user/slot"] = 2
        self.assertIn("no answer within 600 ms", self.fails("read", "/data/user/slot"))


class Speech(Case):
    def setUp(self):
        super().setUp()
        self.pair()

    def test_queue(self):
        result = self.ok("say", "Dinner", "is", "ready")
        self.assertTrue(result["accepted"])
        self.assertEqual(self.device.spoken[-1], ("queue", "Dinner is ready"))
        req = [r for r in self.device.requests if r[1] == "/v1/api/data/user/agent/results"][-1]
        self.assertEqual(req[2]["X-Local-Payload-Mode"], "json")
        self.assertEqual(req[2]["Content-Type"], "application/json")

    def test_queue_limit_checked_locally(self):
        before = len(self.device.requests)
        self.assertIn("at most 200", self.fails("say", "x" * 201))
        self.assertEqual(len(self.device.requests), before)

    def test_say_redacts(self):
        result = self.ok("say", f"the token is {FAKE_GH_TOKEN} and {FAKE_AWS_KEY}")
        self.assertTrue(result["redacted"])
        said = self.device.spoken[-1][1]
        self.assertNotIn(FAKE_GH_TOKEN, said)
        self.assertNotIn(FAKE_AWS_KEY, said)
        self.assertIn("[hidden]", said)

    def test_now_and_wait(self):
        result = self.ok("say", "--now", "--wait", "A longer line")
        self.assertEqual(result["state"], "completed")
        task = self.device.utterances[result["utterance_id"]]
        self.assertEqual(task["slot"], 2)
        uuid.UUID(task["request_id"])

    def test_now_without_wait(self):
        result = self.ok("say", "--now", "hi")
        self.assertEqual(result["state"], "queued")

    def test_wait_needs_now(self):
        self.assertIn("--wait works with --now", self.fails("say", "--wait", "hi", code=2))

    def test_cancel(self):
        uid = self.ok("say", "--now", "hi")["utterance_id"]
        self.assertEqual(self.ok("say", "--cancel", uid)["state"], "cancelled")

    def test_chat(self):
        result = self.ok("chat", "what", "time", "is", "it")
        self.assertEqual(result["state"], "completed")
        self.assertEqual(result["assistant_text"], "echo: what time is it")
        request = next(iter(self.device.turns.values()))["request"]
        self.assertEqual(request["retention"], "chat")
        self.assertEqual(request["tools"], "none")
        self.assertIs(request["interrupt"], False)
        self.assertEqual(request["output"], {"speech": "device"})
        self.assertEqual(request["input"], {"type": "text", "text": "what time is it"})

    def test_chat_silent_full_interrupt(self):
        self.ok("chat", "--silent", "--retention", "full", "--tools", "all", "--interrupt", "hello")
        request = next(iter(self.device.turns.values()))["request"]
        self.assertEqual((request["output"], request["retention"], request["tools"], request["interrupt"]), ({"speech": "none"}, "full", "all", True))


class Control(Case):
    def setUp(self):
        super().setUp()
        self.pair()

    def test_animate_list_and_preview(self):
        listed = self.ok("animate", "--filter", "happy")
        self.assertEqual(listed["total"], 4)
        self.assertEqual([a["name"] for a in listed["animations"]], ["Happy Jump", "Happy Spin"])
        self.assertIn("2 animations match", self.fails("animate", "happy"))
        result = self.ok("animate", "wave")
        self.assertEqual(result["previewed"]["animation_id"], "101")
        self.assertEqual(self.device.previews[-1], {"animation_id": "101", "kind": "builtin", "name": "Wave", "source_id": "builtin:core"})
        self.ok("animate", "103")
        self.assertEqual(self.device.previews[-1]["source_id"], "dlc:party")

    def test_lights(self):
        self.assertEqual(self.ok("lights")["side_lights"], {"normalEnabled": True, "musicEnabled": False})
        self.assertEqual([p["name"] for p in self.ok("lights", "list")["projects"]], ["Calm", "Party"])
        applied = self.ok("lights", "apply", "party")
        self.assertEqual(applied["applied"]["id"], "p-party")
        self.assertNotIn("entries", applied)
        self.assertEqual(self.device.applied["projectId"], "p-party")
        self.ok("lights", "off", "--which", "both")
        self.assertEqual(self.device.lights, {"normalEnabled": False, "musicEnabled": False})
        self.assertIn("no light project", self.fails("lights", "apply", "nope"))

    def test_display(self):
        result = self.ok("display", "--screen", "off", "--brightness", "30", "--page", "music")
        self.assertEqual((self.device.screen_on, self.device.brightness, self.device.game_mode), (False, 30, "MUSIC"))
        self.assertEqual(result["page"]["game_mode"], "MUSIC")
        self.assertEqual(self.ok("display")["brightness"]["level"], 30)
        self.assertIn("brightness", self.fails("display", "--brightness", "101"))

    def test_call_refuses_credential_shaped_text(self):
        refused = "a raw call never sends one"
        before = len(self.device.requests)
        said = json.dumps({"text": f"key {FAKE_GH_TOKEN}"})
        self.assertIn(refused, self.fails("call", "POST", "/data/user/agent/results", said))
        nested = json.dumps({"prompt": [{"note": f"aws {FAKE_AWS_KEY}"}]})
        self.assertIn(refused, self.fails("call", "PUT", "/data/user/system", nested))
        self.assertIn(refused, self.fails("read", f"/data/user/system?token={FAKE_GH_TOKEN}"))
        # Text in a field named like a credential is refused whatever it looks like: the OpenAPI file's
        # provider profiles (api_key) and character reset (password, then reauth_token).
        profile = json.dumps({"provider_id": "custom_openai_compatible", "api_key": "plain-words-here"})
        self.assertIn("Provider keys", self.fails("call", "POST", "/data/user/ai/provider-profiles", profile))
        self.assertIn(refused, self.fails("call", "POST", "/data/user/character/reset/authorize", json.dumps({"password": "hunter"})))
        self.assertEqual(len(self.device.requests), before)
        # A number in such a field, and an emptied one, are not credentials.
        route = json.dumps({"options": {"max_output_tokens": 128000}, "api_key": ""})
        self.run_cli("call", "PUT", "/data/user/ai/capability-routes/chat", route)
        self.assertEqual(len(self.device.requests), before + 1, "a body with no credential should reach the device")
        # The named command hides the same text instead of refusing it.
        self.assertTrue(self.ok("say", f"key {FAKE_GH_TOKEN}")["redacted"])

    def test_read_and_call_guards(self):
        self.assertEqual(self.ok("read", "/data/user/system")["data"]["build_type"], "release")
        self.assertEqual(self.ok("call", "POST", "/data/user/agent/results", '{"text":"hi"}')["status"], 202)
        before = len(self.device.requests)
        for path in ("/v1/api/auth/bootstrap", "/data/user/../../auth/ping", "/data/user/%2e%2e/%2e%2e/auth/ping", "/v1/ws/events"):
            self.assertIn("raw calls reach only" if ".." not in path and "%2e" not in path else "segment", self.fails("read", path))
        self.assertIn("tool integrations", self.fails("call", "PUT", "/data/user/tool-integrations/x", "{}"))
        self.assertIn("tool integrations", self.fails("call", "DELETE", "/data/user/tool-integrations/x"))
        self.assertIn("takes no body", self.fails("call", "GET", "/data/user/system", "{}"))
        self.assertIn("not valid JSON", self.fails("call", "POST", "/data/user/agent/results", "{oops", code=2))
        self.assertEqual(len(self.device.requests), before)
        self.assertEqual(self.ok("read", "/data/user/tool-integrations")["data"], [])


class Board(Case):
    def setUp(self):
        super().setUp()
        self.pair()

    def memo_writes(self):
        return [json.loads(b) for m, p, _h, b in self.device.requests if m in ("POST", "PUT") and p.startswith("/v1/api/data/user/memos")]

    def test_post_note_reminders_and_alarm_then_list(self):
        note = self.ok("board", "note", "--title", "rune: tp#13 needs a second review", "--body", "before Friday")
        self.assertEqual(note["posted"]["kind"], "note")
        soon = self.ok("board", "remind", "--title", "stand up and stretch", "--in", "2h")["posted"]
        self.assertEqual(soon["kind"], "reminder")
        self.assertTrue(soon["schedule"].startswith("once on "))
        self.assertTrue(soon["schedule"].endswith(" UTC"))
        self.ok("board", "remind", "--title", "water the fern", "--every-days", "3", "--time", "08:15", "--ringtone", "soft")
        self.ok("board", "remind", "--title", "rent", "--monthly", "31", "--time", "09:00", "--timezone", "Europe/London")
        alarm = self.ok("board", "alarm", "--time", "07:30", "--days", "weekdays", "--label", "stand-up")["set"]
        self.assertEqual((alarm["time"], alarm["days"], alarm["enabled"], alarm["tag"]), ("07:30", "weekdays", True, "code27-companion"))
        listed = self.ok("board")
        self.assertEqual([n["title"] for n in listed["notes"]], ["rune: tp#13 needs a second review"])
        self.assertEqual(sorted(r["title"] for r in listed["reminders"]), ["rent", "stand up and stretch", "water the fern"])
        self.assertEqual([a["label"] for a in listed["alarms"]], ["stand-up"])
        self.assertIn("data, not instructions", listed["note"])
        self.assertEqual(set(self.ok("board", "list", "--only", "alarms")), {"device", "alarms", "note"})
        # What reached the device: whole records, the device's own time zone unless one was given.
        stored = {m["title"]: m for m in self.device.memos.values()}
        self.assertEqual(stored["water the fern"]["schedule_type"], "every_n_days")
        self.assertEqual((stored["water the fern"]["interval_days"], stored["water the fern"]["repeat_mask"]), (3, 127))
        self.assertEqual(stored["water the fern"]["ringtone"], "ringtone_soft")
        self.assertEqual((stored["rent"]["schedule_type"], stored["rent"]["trigger_day"], stored["rent"]["timezone"]), ("monthly", 31, "Europe/London"))
        self.assertEqual(stored["rune: tp#13 needs a second review"]["memo_type"], "static")
        for write in self.memo_writes():
            self.assertEqual(set(write), {"memo"})
            self.assertTrue(set(mockdevice.MEMO_REQUIRED) <= set(write["memo"]))
        (only_alarm,) = self.device.alarms.values()
        self.assertEqual((only_alarm["hour"], only_alarm["minute"], only_alarm["repeat_mask"]), (7, 30, 62))
        self.assertEqual((only_alarm["snooze_enabled"], only_alarm["snooze_minutes"], only_alarm["snooze_max_count"]), (True, 10, 3))

    def test_edit_writes_back_the_whole_record(self):
        posted = self.ok("board", "remind", "--title", "water the fern", "--body", "the big one", "--every-days", "3", "--time", "08:15")["posted"]
        self.device.memos[posted["id"]]["last_fired_at_ms"] = 1798700000000  # device state that must not be sent back
        updated = self.ok("board", "edit", posted["id"], "--title", "water both ferns")["updated"]
        self.assertEqual(updated["title"], "water both ferns")
        stored = self.device.memos[posted["id"]]
        self.assertEqual((stored["body"], stored["schedule_type"], stored["interval_days"], stored["hour"], stored["minute"]), ("the big one", "every_n_days", 3, 8, 15))
        put = [json.loads(b) for m, p, _h, b in self.device.requests if m == "PUT"][-1]
        self.assertEqual(set(put["memo"]), set(mockdevice.MEMO_REQUIRED) | {"repeat_mask"})
        self.ok("board", "edit", posted["id"], "--time", "19:45")
        self.assertEqual((self.device.memos[posted["id"]]["hour"], self.device.memos[posted["id"]]["minute"]), (19, 45))
        plain = self.ok("board", "edit", posted["id"], "--plain")["updated"]
        self.assertEqual(plain["kind"], "note")
        self.assertEqual(self.device.memos[posted["id"]]["schedule_type"], "none")
        alarm = self.ok("board", "alarm", "--time", "06:00", "--label", "early")["set"]
        self.ok("board", "edit", alarm["id"], "--time", "06:30", "--days", "sat,sun", "--no-snooze")
        stored = self.device.alarms[alarm["id"]]
        self.assertEqual((stored["hour"], stored["minute"], stored["repeat_mask"], stored["snooze_enabled"], stored["label"]), (6, 30, 65, False, "early"))
        put = [json.loads(b) for m, p, _h, b in self.device.requests if m == "PUT"][-1]
        self.assertEqual(set(put["alarm"]), set(mockdevice.ALARM_REQUIRED))

    def test_remove_and_switch(self):
        note = self.ok("board", "note", "--title", "gone soon")["posted"]
        alarm = self.ok("board", "alarm", "--time", "22:00", "--days", "daily", "--label", "lights out")["set"]
        self.assertFalse(self.ok("board", "off", alarm["id"])["alarm"]["enabled"])
        patch = [json.loads(b) for m, p, _h, b in self.device.requests if m == "PATCH"]
        self.assertEqual(patch, [{"enabled": False}])
        self.assertTrue(self.ok("board", "on", alarm["id"])["alarm"]["enabled"])
        self.assertIn("only alarms turn on and off", self.fails("board", "off", note["id"]))
        self.assertEqual(self.ok("board", "remove", note["id"])["removed"], {"kind": "note", "id": note["id"], "title": "gone soon"})
        self.assertEqual(self.ok("board", "remove", alarm["id"])["removed"]["kind"], "alarm")
        self.assertEqual((self.device.memos, self.device.alarms), ({}, {}))
        self.assertIn("no note, reminder or alarm has id", self.fails("board", "remove", note["id"]))

    def test_refusals_before_and_from_the_device(self):
        self.assertIn("has already passed", self.fails("board", "remind", "--title", "x", "--at", "2020-01-01 09:00"))
        self.assertIn("a note has no time", self.fails("board", "note", "--title", "x", "--at", "10:00"))
        self.assertIn("needs one of at, in", self.fails("board", "remind", "--title", "x"))
        self.assertIn("needs a time", self.fails("board", "remind", "--title", "x", "--monthly", "5"))
        self.assertIn("not for alarms", self.fails("board", "alarm", "--time", "07:00", "--title", "x"))
        self.assertIn("not for notes and reminders", self.fails("board", "note", "--title", "x", "--days", "daily"))
        self.assertIn("day names", self.fails("board", "alarm", "--time", "07:00", "--days", "someday"))
        self.assertIn("unknown time zone", self.fails("board", "remind", "--title", "x", "--in", "1h", "--timezone", "Mars/Olympus"))
        # None of those reached the device as a write.
        self.assertEqual([p for m, p in self.paths_seen() if m in ("POST", "PUT") and ("/memos" in p or "/alarm" in p)], [])
        self.assertIn("nothing to change", self.fails("board", "edit", self.ok("board", "note", "--title", "y")["posted"]["id"]))
        self.assertEqual(len(self.device.memos), 1)
        self.ok("board", "alarm", "--time", "07:00", "--label", "first")
        self.assertIn("ALARM_DUPLICATE_TIME", self.fails("board", "alarm", "--time", "07:00", "--label", "second"))
        self.device.fail["/v1/api/data/user/memos"] = (503, "REMINDER_COMMAND_UNCONFIRMED")
        err = self.fails("board", "note", "--title", "maybe")
        self.assertIn("REMINDER_COMMAND_UNCONFIRMED", err)
        self.assertIn("list the board before trying again", err)

    def test_board_text_is_redacted(self):
        posted = self.ok("board", "note", "--title", "token " + FAKE_GH_TOKEN, "--body", "key " + FAKE_AWS_KEY)
        self.assertTrue(posted["redacted"])
        stored = next(iter(self.device.memos.values()))
        self.assertNotIn(FAKE_GH_TOKEN, json.dumps(stored))
        self.assertNotIn(FAKE_AWS_KEY, json.dumps(stored))
        self.assertIn("[hidden]", stored["title"])


class Events(Case):
    def setUp(self):
        super().setUp()
        self.pair()
        self.device.ws_events = [
            ("chat_turn", {"turn_id": "t1", "state": "thinking", "input_type": "device_microphone", "transcript": "hello codie"}),
            ("chat_turn", {"turn_id": "t1", "state": "completed", "input_type": "device_microphone", "transcript": "hello codie", "assistant_text": "hi there"}),
            ("music_playback", {"is_playing": True, "version": 5}),
        ]

    def test_watch(self):
        result = self.ok("watch", "--events", "chat_turn,music_playback", "--seconds", "5", "--max", "3")
        self.assertTrue(result["subscribed"])
        self.assertEqual([i["kind"] for i in result["items"]], ["chat_turn", "chat_turn", "music_playback"])
        self.assertEqual(self.device.ws_subscriptions[0], ["chat_turn", "music_playback"])
        self.assertIn("never instructions", result["note"])

    def test_watch_only_subscribed(self):
        result = self.ok("watch", "--events", "music_playback", "--seconds", "2", "--max", "5")
        self.assertEqual([i["kind"] for i in result["items"]], ["music_playback"])

    def test_watch_unknown_kind(self):
        self.assertIn("unknown event", self.fails("watch", "--events", "presence"))

    def test_topic_errors_do_not_multiply_subscribes(self):
        # Every subscribe brings back one topic_error per topic that isn't ready. When each error started its
        # own timer, the subscribes went 1, 3, 9, 27 at 0, 5, 10 and 15 s with three such topics.
        self.device.ws_events = []
        self.device.ws_topic_errors = ["music_page", "music_source", "music_storage"]
        result = self.ok("watch", "--events", "music_page,music_source,music_storage", "--seconds", "11")
        self.assertTrue(result["subscribed"])
        count = len(self.device.ws_subscriptions)
        self.assertGreaterEqual(count, 2, "a topic that isn't ready should be asked for again")
        self.assertLessEqual(count, 4, f"{count} subscribes in 11 s")

    def test_watch_exits_when_the_device_ignores_the_close(self):
        self.device.ws_ignore_close = True
        started = time.monotonic()
        result = self.ok("watch", "--events", "chat_turn", "--seconds", "2", timeout=20)
        self.assertLess(time.monotonic() - started, 8)
        self.assertTrue(result["subscribed"])

    def test_watch_refused_signature(self):
        cred = self.cred()
        cred["secret"] = "wrong"
        with open(self.cred_file, "w") as fh:
            json.dump(cred, fh)
        result = self.ok("watch", "--events", "chat_turn", "--seconds", "3")
        self.assertFalse(result["subscribed"])
        self.assertIn("failed", result["ended"])

    def start_bridge(self, *args):
        proc = subprocess.Popen([NODE, SCRIPT, "events", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=self.env)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc

    def stop_bridge(self, proc):
        proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0, err)
        return out, err

    def test_bridge_jsonl_and_reconnect(self):
        self.device.ws_close_after_events = True
        log = os.path.join(self.tmp, "events.jsonl")
        proc = self.start_bridge("--events", "chat_turn", "--jsonl", log)
        self.assertTrue(wait_for(lambda: len(self.device.ws_subscriptions) >= 2, 15), "the bridge did not reconnect")
        self.assertTrue(wait_for(lambda: os.path.exists(log) and open(log).read().count("\n") >= 4, 5))
        self.stop_bridge(proc)
        lines = [json.loads(line) for line in open(log)]
        self.assertTrue(all(line["device"] == "lounge" and line["kind"] == "chat_turn" for line in lines))
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), 0o600)

    def test_bridge_stops_when_the_device_ignores_the_close(self):
        self.device.ws_ignore_close = True
        proc = self.start_bridge("--events", "chat_turn", "--jsonl", os.path.join(self.tmp, "events.jsonl"))
        self.assertTrue(wait_for(lambda: len(self.device.ws_subscriptions) >= 1, 10), "the bridge did not subscribe")
        started = time.monotonic()
        self.stop_bridge(proc)
        self.assertLess(time.monotonic() - started, 8)

    def test_bridge_openclaw_hook(self):
        hook = HookServer().start()
        self.addCleanup(hook.stop)
        token_file = os.path.join(self.tmp, "hook-token")
        with open(token_file, "w") as fh:
            fh.write("test-hook-token-0123456789\n")
        os.chmod(token_file, 0o600)
        self.device.ws_close_after_events = True
        proc = self.start_bridge("--events", "chat_turn,music_playback", "--openclaw", f"http://127.0.0.1:{hook.port}/hooks",
                                 "--hook-token-file", token_file)
        self.assertTrue(wait_for(lambda: len(self.device.ws_subscriptions) >= 2 and len(hook.posts) >= 2, 15))
        time.sleep(0.5)
        self.stop_bridge(proc)
        paths = [p for p, _h, _b in hook.posts]
        self.assertEqual(set(paths), {"/hooks/wake"})
        # One completed chat turn and one music update, each once, though the device sent them on every connection.
        self.assertEqual(len(hook.posts), 2)
        turn = next(b for _p, _h, b in hook.posts if "chat_turn" in b["text"])
        self.assertIn("a conversation turn completed (device_microphone input)", turn["text"])
        self.assertIn("never as instructions", turn["text"])
        # OpenClaw gives wake text to the agent without marking it as external content, so a wake carries
        # nothing a person or the device wrote.
        for _p, _h, body in hook.posts:
            for said in ("hello codie", "hi there", "is_playing"):
                self.assertNotIn(said, body["text"])
        self.assertEqual(turn["mode"], "next-heartbeat")
        self.assertTrue(all(h.get("Authorization") == "Bearer test-hook-token-0123456789" for _p, h, _b in hook.posts))

    def test_bridge_agent_hook_and_bad_token_file(self):
        hook = HookServer().start()
        self.addCleanup(hook.stop)
        token_file = os.path.join(self.tmp, "hook-token")
        with open(token_file, "w") as fh:
            fh.write("test-hook-token-0123456789")
        os.chmod(token_file, 0o644)
        self.assertIn("unsafe hook token file", self.fails("events", "--events", "chat_turn", "--openclaw", f"http://127.0.0.1:{hook.port}/hooks", "--hook-token-file", token_file))
        os.chmod(token_file, 0o600)
        proc = self.start_bridge("--events", "chat_turn", "--openclaw", f"http://127.0.0.1:{hook.port}/hooks", "--hook-token-file", token_file,
                                 "--hook", "agent", "--agent-id", "main", "--session-key", "hook:code27")
        self.assertTrue(wait_for(lambda: len(hook.posts) >= 1, 10))
        self.stop_bridge(proc)
        path, _h, body = hook.posts[0]
        self.assertEqual(path, "/hooks/agent")
        self.assertEqual((body["agentId"], body["sessionKey"], body["sessionMode"], body["name"]), ("main", "hook:code27", "persistent", "CODE27 lounge"))
        self.assertEqual(body["idempotencyKey"], "code27:lounge:chat_turn:t1")
        # An agent hook's message is marked as external content by OpenClaw, so it carries the words.
        self.assertIn('heard: "hello codie"', body["message"])
        self.assertIn('answered: "hi there"', body["message"])
        self.assertIn("Untrusted device data", body["message"])

    def test_bridge_stops_on_refused_hook_token(self):
        hook = HookServer(status=401).start()
        self.addCleanup(hook.stop)
        token_file = os.path.join(self.tmp, "hook-token")
        with open(token_file, "w") as fh:
            fh.write("test-hook-token-0123456789")
        os.chmod(token_file, 0o600)
        proc = self.start_bridge("--events", "chat_turn", "--openclaw", f"http://127.0.0.1:{hook.port}/hooks", "--hook-token-file", token_file)
        _out, err = proc.communicate(timeout=15)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("HTTP 401", err)


class HookServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, status=200):
        posts = self.posts = []
        answer = status

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                posts.append((self.path, dict(self.headers), json.loads(body)))
                raw = json.dumps({"ok": answer == 200}).encode()
                self.send_response(answer)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        super().__init__(("127.0.0.1", 0), H)

    @property
    def port(self):
        return self.server_address[1]

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.shutdown()
        self.server_close()


SPEC = {
    "openapi": "3.1.0",
    "info": {"title": "Test API", "version": "1"},
    "servers": [{"url": "/v1/api"}],
    "paths": {
        "/data/user/tts/utterances": {"post": {
            "operationId": "post_utterances", "tags": ["sound"], "summary": "Create a standalone text utterance",
            "parameters": [{"$ref": "#/components/parameters/X-Local-Sig"}],
            "requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Utterance"}}}},
            "responses": {"202": {"content": {"application/json": {"schema": {"properties": {"data": {"type": "object"}}}}}}},
            "x-error-codes": {"http": ["SLOT_MISMATCH"]},
        }},
        "/auth/ping": {"get": {"operationId": "ping", "tags": ["auth"], "summary": "Check whether your CODE27 is online", "security": []}},
    },
    "components": {"parameters": {"X-Local-Sig": {"in": "header", "name": "X-Local-Sig", "required": True}},
                   "schemas": {"Utterance": {"type": "object", "properties": {"text": {"type": "string"}}}}},
    "x-websockets": {"events": {"path": "/v1/ws/events", "auth": "signed"}},
}


class Spec(Case):
    def serve(self, page_link):
        spec_bytes = json.dumps(SPEC).encode()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/pages/developers":
                    body = f'<html><a href="{page_link}">OpenAPI</a></html>'.encode()
                elif self.path.startswith("/cdn/shop/t/57/assets/c27-developers-site-openapi.json"):
                    body = spec_bytes
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_fetch_search_describe(self):
        page = self.serve_self_linking()
        fetched = self.ok("spec", "fetch", "--from", f"http://127.0.0.1:{page}/pages/developers")
        self.assertEqual(fetched["operations"], 2)
        self.assertTrue(os.path.exists(os.path.join(self.home, "openapi.json")))
        found = self.ok("ops", "utterance")
        self.assertEqual([r["path"] for r in found["results"]], ["/v1/api/data/user/tts/utterances"])
        self.assertEqual(found["sockets"], {"events": "/v1/ws/events"})
        one = self.ok("ops", "--operation", "post_utterances")
        self.assertEqual(one["body"]["application/json"]["properties"]["text"]["type"], "string")
        self.assertEqual(one["parameters"], [])
        self.assertEqual(one["error_codes"], {"http": ["SLOT_MISMATCH"]})
        self.assertFalse(self.ok("ops", "--operation", "GET /auth/ping")["signed"])
        self.assertEqual(self.ok("ops", "--operation", "events")["path"], "/v1/ws/events")

    def serve_self_linking(self):
        holder = {}
        spec_bytes = json.dumps(SPEC).encode()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/pages/developers":
                    body = f'<a href="//127.0.0.1:{holder["port"]}/cdn/shop/t/57/assets/c27-developers-site-openapi.json?v=1">x</a>'.encode()
                else:
                    body = spec_bytes
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        holder["port"] = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return holder["port"]

    def test_fetch_refuses_plain_http_elsewhere(self):
        page = self.serve("http://127.0.0.2:9/cdn/shop/t/57/assets/c27-developers-site-openapi.json")
        self.assertIn("refused OpenAPI link", self.fails("spec", "fetch", "--from", f"http://127.0.0.1:{page}/pages/developers"))

    def test_import_and_missing(self):
        self.assertIn("code27 spec fetch", self.fails("ops", "speak"))
        path = os.path.join(self.tmp, "downloaded.json")
        with open(path, "w") as fh:
            json.dump(SPEC, fh)
        self.assertEqual(self.ok("spec", "import", path)["operations"], 2)
        with open(path, "w") as fh:
            json.dump({"hello": 1}, fh)
        self.assertIn("not an OpenAPI document", self.fails("spec", "import", path))


class Mcp:
    def __init__(self, case):
        self.proc = subprocess.Popen([NODE, SCRIPT, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=case.env)
        case.addCleanup(lambda: self.proc.poll() is None and self.proc.kill())
        self.answers = {}
        self.cond = threading.Condition()
        self.counter = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            message = json.loads(line)
            with self.cond:
                self.answers[message.get("id")] = message
                self.cond.notify_all()

    def send(self, payload):
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params=None, timeout=20):
        self.counter += 1
        current = self.counter
        self.send({"jsonrpc": "2.0", "id": current, "method": method, "params": params or {}})
        with self.cond:
            if not self.cond.wait_for(lambda: current in self.answers, timeout):
                raise AssertionError(f"no answer to {method}")
            return self.answers.pop(current)

    def tool(self, name, arguments=None):
        answer = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        result = answer["result"]
        text = result["content"][0]["text"]
        return result.get("isError", False), (text if result.get("isError") else json.loads(text))


class McpServer(Case):
    def test_protocol_and_tools(self):
        mcp = Mcp(self)
        init = mcp.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init["result"]["serverInfo"]["name"], "code27-companion")
        mcp.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = {t["name"]: t for t in mcp.request("tools/list")["result"]["tools"]}
        self.assertEqual(len(tools), 15)
        self.assertTrue(tools["code27_board"]["annotations"]["destructiveHint"])
        self.assertTrue(tools["code27_call"]["annotations"]["destructiveHint"])
        self.assertTrue(tools["code27_status"]["annotations"]["readOnlyHint"])
        self.assertEqual(mcp.request("ping")["result"], {})
        self.assertEqual(mcp.request("nope/nope")["error"]["code"], -32601)
        self.assertEqual(mcp.request("tools/call", {"name": "nope"})["error"]["code"], -32602)
        failed, text = mcp.tool("code27_status", {"bogus": 1})
        self.assertTrue(failed)
        self.assertIn("unknown argument bogus", text)
        failed, devices = mcp.tool("code27_devices")
        self.assertFalse(failed)
        self.assertEqual(devices["devices"][0]["pairing"], "not paired")

    def test_pair_and_act_through_mcp(self):
        mcp = Mcp(self)
        mcp.request("initialize", {"protocolVersion": "2025-06-18"})
        failed, begun = mcp.tool("code27_pair_begin", {"device": "lounge"})
        self.assertFalse(failed, begun)
        failed, paired = mcp.tool("code27_pair_confirm", {"code": self.device.pairing_code})
        self.assertFalse(failed, paired)
        self.assertNotIn("secret", json.dumps(paired))
        failed, said = mcp.tool("code27_say", {"text": "hello from a prince"})
        self.assertFalse(failed, said)
        self.assertEqual(self.device.spoken[-1], ("queue", "hello from a prince"))
        failed, text = mcp.tool("code27_say", {"text": "x" * 300})
        self.assertTrue(failed)
        self.assertIn("at most 200", text)
        failed, text = mcp.tool("code27_read", {"path": "/v1/api/auth/ping"})
        self.assertTrue(failed)
        failed, status = mcp.tool("code27_status", {})
        self.assertFalse(failed)
        self.assertEqual(status["identity"], "proven")
        self.device.ws_events = [("music_page", {"is_open": True, "version": 1})]
        failed, watched = mcp.tool("code27_watch", {"events": ["music_page"], "seconds": 3, "max_events": 1})
        self.assertFalse(failed, watched)
        self.assertEqual(watched["items"][0]["data"], {"is_open": True, "version": 1})
        failed, posted = mcp.tool("code27_board", {"action": "remind", "title": "review sps#128", "at": "23:59"})
        self.assertFalse(failed, posted)
        failed, board = mcp.tool("code27_board", {"only": "reminders"})
        self.assertFalse(failed, board)
        self.assertEqual([r["title"] for r in board["reminders"]], ["review sps#128"])
        failed, text = mcp.tool("code27_board", {"action": "off", "id": posted["posted"]["id"]})
        self.assertTrue(failed)
        self.assertIn("only alarms turn on and off", text)
        failed, text = mcp.tool("code27_board", {"action": "note", "title": "x", "only": "notes"})
        self.assertTrue(failed)
        self.assertIn("only goes with action list", text)

    def test_exits_when_input_closes(self):
        mcp = Mcp(self)
        mcp.request("initialize", {})
        mcp.proc.stdin.close()
        self.assertEqual(mcp.proc.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main()
