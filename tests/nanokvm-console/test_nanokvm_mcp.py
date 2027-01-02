"""Drive the real nanokvm-console bridge (node, over stdio) against local mock boxes (mockbox.py).

NANOKVM_TEST_SCRIPT runs the same tests against another copy of the bridge; the guard mutation
test uses it to show each refusal test fails once its guard is removed.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mockbox  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLUGIN = os.path.join(ROOT, "plugins", "nanokvm-console")
SCRIPT = os.environ.get("NANOKVM_TEST_SCRIPT") or os.path.join(PLUGIN, "scripts", "nanokvm-mcp")
NODE = shutil.which("node")

# Shaped like a NanoKVM MCP API key (server/service/ai/config.go generateAPIKey), but made up.
KEY_A = "nag_mcp_" + ("testonly-a-" * 4)[:43]
KEY_B = "nag_mcp_" + ("testonly-b-" * 4)[:43]
KEY_C = "nag_mcp_" + ("testonly-c-" * 4)[:43]
CONSOLE_TOOLS = ["click_mouse", "move_mouse", "press_keys", "screenshot", "scroll_mouse", "type_text"]
CERTS = {}


def unknown(tool):
    """How an error ends when the box got the call but its reply doesn't say what became of it."""
    return re.escape(f": the outcome of {tool} is unknown; take a screenshot before acting again") + "$"


def setUpModule():
    if not NODE:
        if os.environ.get("CI"):
            raise RuntimeError("node is required for the nanokvm-console tests")
        raise unittest.SkipTest("node not found")
    directory = tempfile.mkdtemp(prefix="nanokvm-certs-")
    unittest.addModuleCleanup(shutil.rmtree, directory, True)
    for name in ("a", "b"):
        CERTS[name] = mockbox.make_cert(directory, name)


class Bridge:
    def __init__(self, case, targets, env=None):
        self.case = case
        self.config = os.path.join(case.tmp, "targets.json")
        self.write(targets)
        self.proc = subprocess.Popen([NODE, SCRIPT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True,
                                     env={**os.environ, "NANOKVM_CONFIG": self.config, **(env or {})})
        case.addCleanup(self.kill)
        self.lines, self.errors, self.answers = [], [], {}
        self.ready = threading.Condition()
        self.counter = 0
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def write(self, targets):
        with open(self.config, "w") as fh:
            json.dump({"targets": targets}, fh)

    def _read_stdout(self):
        for line in self.proc.stdout:
            message = json.loads(line)
            with self.ready:
                self.lines.append(line)
                self.answers[message.get("id")] = message
                self.ready.notify_all()

    def _read_stderr(self):
        for line in self.proc.stderr:
            with self.ready:
                self.errors.append(line)
                self.ready.notify_all()

    @property
    def stderr(self):
        return "".join(self.errors)

    @property
    def output(self):
        return "".join(self.lines) + self.stderr

    def send_line(self, line, answer_id=None, timeout=10):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        with self.ready:
            if not self.ready.wait_for(lambda: answer_id in self.answers, timeout):
                raise AssertionError(f"no answer to {line!r} within {timeout}s; stderr: {self.stderr}")
            return self.answers.pop(answer_id)

    def request(self, method, params=None, timeout=10):
        self.counter += 1
        current = self.counter
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": current, "method": method,
                                          "params": params or {}}) + "\n")
        self.proc.stdin.flush()
        with self.ready:
            if not self.ready.wait_for(lambda: current in self.answers, timeout):
                raise AssertionError(f"no answer to {method} within {timeout}s; stderr: {self.stderr}")
            return self.answers.pop(current)

    def start(self):
        answer = self.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                             "clientInfo": {"name": "test", "version": "1"}})
        self.case.assertEqual(answer["result"]["serverInfo"]["name"], "nanokvm-console")
        return self

    def tools(self):
        return {tool["name"]: tool for tool in self.request("tools/list")["result"]["tools"]}

    def call(self, tool, timeout=10, **arguments):
        return self.request("tools/call", {"name": tool, "arguments": arguments}, timeout)

    def error(self, tool, **arguments):
        answer = self.call(tool, **arguments)
        self.case.assertIn("error", answer, answer)
        return answer["error"]["message"]

    def close(self, timeout=10):
        self.proc.stdin.close()
        return self.proc.wait(timeout)

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="nanokvm-test-")
        self.addCleanup(temp.cleanup)
        self.tmp = temp.name

    def box(self, cert="a", api_key=KEY_A, **options):
        box = mockbox.Box(CERTS[cert], api_key=api_key, **options)
        self.addCleanup(box.stop)
        return box

    def silent_box(self):
        box = mockbox.SilentBox()
        self.addCleanup(box.stop)
        return box

    def key_file(self, value, name="box.key", mode=0o600):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as fh:
            fh.write(value)
        os.chmod(path, mode)
        return path

    def target(self, box, name="box-a", key=KEY_A, cert="a", key_name=None, **extra):
        entry = {"name": name, "url": box.url, "spki_sha256": "sha256//" + CERTS[cert][2],
                 "key_file": self.key_file(key, key_name or name + ".key")}
        entry.update(extra)
        return entry

    def bridge(self, *targets, env=None):
        return Bridge(self, list(targets), env).start()

    def assertStderr(self, bridge, pattern, timeout=5):
        # The bridge writes a diagnostic before its answer, but stderr is read on another thread than the answer.
        with bridge.ready:
            bridge.ready.wait_for(lambda: re.search(pattern, bridge.stderr), timeout)
        self.assertRegex(bridge.stderr, pattern)

    def assertNothingSent(self, box, bridge, secret=KEY_A):
        self.assertEqual(box.requests, [])
        self.assertEqual(box.plaintext, 0)
        self.assertNotIn(secret, bridge.output)


class EndToEnd(Case):
    def round_trip(self, **box_options):
        box = self.box(**box_options)
        bridge = self.bridge(self.target(box))
        tools = bridge.tools()
        self.assertEqual(sorted(tools), sorted(["nanokvm_targets", *CONSOLE_TOOLS]))
        self.assertEqual(tools["screenshot"]["inputSchema"]["properties"]["target"], {"type": "string", "enum": ["box-a"]})
        self.assertEqual(tools["move_mouse"]["inputSchema"]["required"], ["mode", "target"])
        inventory = json.loads(bridge.call("nanokvm_targets")["result"]["content"][0]["text"])
        self.assertEqual(inventory, [{"name": "box-a", "host": f"127.0.0.1:{box.port}", "spki_sha256": CERTS["a"][2]}])
        self.assertNotIn(self.tmp, json.dumps(inventory))
        answer = bridge.call("screenshot", target="box-a", quality=80)
        self.assertEqual(answer["result"]["content"], [mockbox.IMAGE])
        self.assertEqual(box.executed, [("screenshot", {"quality": 80})])
        self.assertEqual(box.methods()[:3], [("POST", "initialize"), ("POST", "notifications/initialized"),
                                             ("POST", "tools/list")])
        self.assertTrue(all(r.auth == f"Bearer {KEY_A}" and r.path == "/api/mcp" for r in box.requests))
        self.assertNotIn(KEY_A, bridge.output)
        return box, bridge

    def test_sse_round_trip(self):
        self.round_trip()

    def test_json_round_trip(self):
        self.round_trip(json_responses=True)

    def test_ipv6_literal_url(self):
        try:
            box = self.box(host="::1")
        except OSError:
            self.skipTest("no IPv6 loopback")
        bridge = self.bridge(self.target(box))
        self.assertEqual(bridge.call("screenshot", target="box-a")["result"]["content"], [mockbox.IMAGE])
        inventory = json.loads(bridge.call("nanokvm_targets")["result"]["content"][0]["text"])
        self.assertEqual(inventory[0]["host"], f"[::1]:{box.port}")

    def test_deadline_beyond_the_timer_range_is_capped(self):
        box = self.box()
        bridge = self.bridge(self.target(box), env={"NANOKVM_TIMEOUT_MS": "99999999999"})
        self.assertEqual(bridge.call("screenshot", target="box-a")["result"]["content"], [mockbox.IMAGE])

    def test_jsonrpc_error_codes(self):
        box = self.box()
        bridge = self.bridge(self.target(box))
        self.assertEqual(bridge.send_line("{not json")["error"]["code"], -32700)
        self.assertEqual(bridge.send_line("[]")["error"]["code"], -32600)
        self.assertEqual(bridge.request("resources/list")["error"]["code"], -32601)
        self.assertEqual(bridge.send_line('{"jsonrpc":"2.0","id":"no-method"}', "no-method")["error"]["code"], -32600)
        # A notification sent with an id still gets a valid response: a result or an error, never neither.
        answer = bridge.send_line('{"jsonrpc":"2.0","id":"n","method":"notifications/initialized"}', "n")
        self.assertTrue("result" in answer or "error" in answer, answer)
        self.assertEqual(bridge.request("ping")["result"], {})
        self.assertEqual(box.requests, [])

    def test_ping_contacts_nothing(self):
        box = self.box()
        bridge = self.bridge(self.target(box))
        self.assertEqual(bridge.request("ping")["result"], {})
        self.assertEqual(box.requests, [])

    def test_key_is_read_at_call_time(self):
        box = self.box()
        bridge = self.bridge(self.target(box))
        bridge.call("screenshot", target="box-a")
        box.api_key = KEY_B
        self.key_file(KEY_B, "box-a.key")
        self.assertIn("result", bridge.call("screenshot", target="box-a"))
        self.assertEqual(box.requests[-1].auth, f"Bearer {KEY_B}")


class PinAndTransport(Case):
    def test_wrong_pin_sends_nothing(self):
        box = self.box(cert="a")
        bridge = self.bridge(self.target(box, cert="b"))
        answer = bridge.call("screenshot", target="box-a")
        self.assertNothingSent(box, bridge)
        self.assertRegex(answer["error"]["message"], "SPKI pin mismatch for box-a: expected " + re.escape(CERTS["b"][2]) + ", received " + re.escape(CERTS["a"][2]))

    def test_redirect_is_refused_without_contacting_its_location(self):
        elsewhere = self.box(cert="b", api_key=KEY_A)
        box = self.box(redirect_to=elsewhere.url)
        bridge = self.bridge(self.target(box))
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"redirect refused for box-a: HTTP 302")
        self.assertEqual(len(box.requests), 1)
        self.assertNothingSent(elsewhere, bridge)

    def test_config_refusals_send_nothing(self):
        url, pin, key, tools, name = (r"invalid URL for target box-a", r"invalid SPKI pin for target box-a",
                                      r"invalid key_file for target box-a", r"invalid allow_tools for target box-a",
                                      r"invalid or duplicate target name")
        for case, change, message in [
            ("plain http", lambda u: {"url": u.replace("https:", "http:")}, url),
            ("user in URL", lambda u: {"url": u.replace("https://", "https://user@")}, url),
            ("password in URL", lambda u: {"url": u.replace("https://", "https://:pw@")}, url),
            ("query", lambda u: {"url": u + "?x=1"}, url),
            ("fragment", lambda u: {"url": u + "#x"}, url),
            ("other path", lambda u: {"url": u.replace("/api/mcp", "/api/other")}, url),
            ("pin too short", lambda u: {"spki_sha256": "sha256//abc"}, pin),
            ("pin not base64", lambda u: {"spki_sha256": "sha256//" + "!" * 43 + "="}, pin),
            ("relative key path", lambda u: {"key_file": "box.key"}, key),
            ("unknown tool in allow_tools", lambda u: {"allow_tools": ["screenshot", "shell"]}, tools),
            ("bad target name", lambda u: {"name": "box a"}, name),
        ]:
            with self.subTest(case):
                box = self.box()
                bridge = self.bridge(self.target(box, **change(box.url)))
                answer = bridge.request("tools/list")
                self.assertNothingSent(box, bridge)
                self.assertRegex(answer["error"]["message"], message)

    def test_duplicate_target_names_refused(self):
        box = self.box()
        bridge = self.bridge(self.target(box), self.target(box))
        self.assertRegex(bridge.request("tools/list")["error"]["message"], r"invalid or duplicate target name")
        self.assertNothingSent(box, bridge)


class KeyFile(Case):
    def refused(self, path_or_key, pattern, mode=0o600, env=None):
        box = self.box()
        entry = self.target(box)
        if path_or_key.startswith("/"):
            entry["key_file"] = path_or_key
        else:
            os.chmod(entry["key_file"], mode)
            with open(entry["key_file"], "w") as fh:
                fh.write(path_or_key)
        bridge = self.bridge(entry, env=env)
        answer = bridge.call("screenshot", target="box-a")
        self.assertNothingSent(box, bridge)
        self.assertRegex(answer["error"]["message"], pattern)

    def test_key_owned_by_another_user_refused(self):
        # Unprivileged tests can't chown, so the bridge is told it runs as another user.
        preload = os.path.join(self.tmp, "other-user.js")
        with open(preload, "w") as fh:
            fh.write("const uid = process.getuid();\nprocess.getuid = () => uid + 1;\n")
        self.refused(KEY_A, r"unsafe key file for target box-a", env={"NODE_OPTIONS": f"--require {preload}"})

    def test_group_or_other_readable_key_refused(self):
        for mode in (0o640, 0o604, 0o660):
            with self.subTest(oct(mode)):
                self.refused(KEY_A, r"unsafe key file for target box-a", mode)

    def test_missing_key_refused(self):
        self.refused(os.path.join(self.tmp, "absent.key"), r"unsafe or missing key file for target box-a")

    def test_symlinked_key_refused(self):
        real = self.key_file(KEY_A, "real.key")
        link = os.path.join(self.tmp, "link.key")
        os.symlink(real, link)
        self.refused(link, r"unsafe or missing key file for target box-a")

    def test_key_that_is_not_a_regular_file_refused(self):
        directory = os.path.join(self.tmp, "keydir")
        os.mkdir(directory, 0o700)
        self.refused(directory, r"unsafe key file for target box-a")

    def test_fifo_key_refused_without_hanging(self):
        fifo = os.path.join(self.tmp, "key.fifo")
        os.mkfifo(fifo, 0o600)
        self.refused(fifo, r"unsafe key file for target box-a")

    def test_key_not_shaped_like_a_device_key_refused(self):
        for token in ["", " " + KEY_A, KEY_A + "\n", KEY_A + " extra", "${NANOKVM_KEY}", "$(cat key)", "<key>",
                      "changeme", "placeholder", "admin", "nag_mcp_", KEY_A[:-1], KEY_A + "A",
                      "nag_mcp_" + "a+b/" * 10 + "abc", "NAG_MCP_" + KEY_A[8:], KEY_A.replace("nag_mcp_", "nag-mcp-")]:
            with self.subTest(token=token):
                self.refused(token, r"invalid key token for target box-a")


class Sessions(Case):
    def test_reboot_reinitializes_once(self):
        box = self.box(expire=1)
        bridge = self.bridge(self.target(box))
        bridge.tools()
        self.assertEqual(bridge.call("press_keys", target="box-a", keys=["Enter"])["result"]["structuredContent"], {"ok": True})
        self.assertEqual(box.initializations, 2)
        self.assertEqual(box.executed, [("press_keys", {"keys": ["Enter"]})])

    def test_second_404_fails(self):
        box = self.box(expire=2)
        bridge = self.bridge(self.target(box))
        bridge.tools()
        self.assertRegex(bridge.error("press_keys", target="box-a", keys=["Enter"]), r"session expired for box-a")
        self.assertEqual(box.initializations, 2)
        self.assertEqual(box.executed, [])

    def test_jsonrpc_error_is_reported_and_never_resent(self):
        # A JSON-RPC error is not how the device's SDK says a session is gone (that is HTTP 404),
        # and the call it answers may already have been carried out.
        for error in ({"code": -32001, "message": "session expired"},
                      {"code": 0, "message": "invalid session state"}):
            with self.subTest(error=error):
                box = self.box(rpc_error=error)
                bridge = self.bridge(self.target(box))
                bridge.tools()
                self.assertRegex(bridge.error("type_text", target="box-a", text="ls\n"),
                                 rf"remote tools/call failed for box-a: code {error['code']}")
                self.assertEqual(box.executed, [("type_text", {"text": "ls\n"})])
                self.assertEqual(box.initializations, 1)

    def test_stream_that_ends_without_the_answer_is_an_error(self):
        box = self.box(empty_stream=True)
        bridge = self.bridge(self.target(box))
        bridge.tools()
        answer = bridge.call("click_mouse", target="box-a", button="left")
        self.assertRegex(answer.get("error", {}).get("message", ""),
                         r"remote tools/call for box-a returned no response" + unknown("click_mouse"), answer)
        self.assertEqual([m for m in box.methods() if m[1] == "tools/call"], [("POST", "tools/call")])

    def test_json_answer_to_another_request_is_an_error(self):
        box = self.box(json_responses=True, wrong_id=True)
        bridge = self.bridge(self.target(box))
        bridge.tools()
        self.assertRegex(bridge.error("screenshot", target="box-a"),
                         r"remote tools/call for box-a returned no response" + unknown("screenshot"))

    def test_server_request_with_the_same_id_is_not_taken_for_the_answer(self):
        box = self.box(request_first=True)
        bridge = self.bridge(self.target(box))
        bridge.tools()
        self.assertEqual(bridge.call("screenshot", target="box-a")["result"]["content"], [mockbox.IMAGE])

    def test_sessions_are_deleted_when_the_client_closes(self):
        box = self.box()
        idle = self.box(cert="b", api_key=KEY_B)
        bridge = self.bridge(self.target(box), self.target(idle, name="box-b", key=KEY_B, cert="b"))
        bridge.call("screenshot", target="box-a")
        self.assertEqual(bridge.close(), 0)
        last = box.requests[-1]
        self.assertEqual((last.method, last.session, last.auth), ("DELETE", "session-1", f"Bearer {KEY_A}"))
        self.assertEqual([m for m in box.methods() if m[0] == "DELETE"], [("DELETE", None)])
        self.assertEqual(box.sessions, set())
        self.assertEqual(idle.requests, [])

    def test_a_box_that_never_answers_the_delete_costs_one_deadline(self):
        box = self.box(hang_delete=True)
        bridge = self.bridge(self.target(box), env={"NANOKVM_TIMEOUT_MS": "500"})
        bridge.call("screenshot", target="box-a")
        started = time.monotonic()
        self.assertEqual(bridge.close(), 0)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(box.requests[-1].method, "DELETE")

    def test_a_stopped_box_does_not_hold_the_exit(self):
        box = self.box()
        bridge = self.bridge(self.target(box), env={"NANOKVM_TIMEOUT_MS": "500"})
        bridge.call("screenshot", target="box-a")
        box.stop()
        started = time.monotonic()
        self.assertEqual(bridge.close(), 0)
        self.assertLess(time.monotonic() - started, 3)
        self.assertNotEqual(box.requests[-1].method, "DELETE")

    def test_a_key_file_that_now_holds_another_key_is_not_sent_to_the_old_box(self):
        # The entry moves to another box and its key file is overwritten with that box's key: the old box's
        # session is left open rather than ended with the new key.
        old = self.box()
        new = self.box(cert="b", api_key=KEY_B)
        bridge = self.bridge(self.target(old))
        bridge.call("screenshot", target="box-a")
        bridge.write([self.target(new, key=KEY_B, cert="b")])
        bridge.call("screenshot", target="box-a")
        self.assertEqual(bridge.close(), 0)
        self.assertEqual({r.auth for r in old.requests}, {f"Bearer {KEY_A}"})
        self.assertEqual(old.sessions, {"session-1"})
        self.assertEqual(new.requests[-1].method, "DELETE")

    def test_404_without_a_session_is_not_a_lost_session(self):
        box = self.box(no_route=True)
        bridge = self.bridge(self.target(box))
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"box-a has no MCP endpoint at /api/mcp \(HTTP 404\)")
        self.assertEqual(len(box.requests), 1)

    def test_session_left_half_open_is_deleted_on_close(self):
        box = self.box(fail_initialized=True)
        bridge = self.bridge(self.target(box))
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"remote HTTP 500 for box-a")
        self.assertEqual(bridge.close(), 0)
        self.assertIn(("DELETE", "session-1"), [(r.method, r.session) for r in box.requests])
        self.assertEqual(box.sessions, set())

    def test_session_of_a_refused_or_failed_initialize_is_deleted_on_close(self):
        # A reply to initialize can name a session and still be an error or be refused. go-sdk closes such a
        # session itself; the mock keeps it, as a server that didn't would, and the bridge deletes it on close.
        for envelope, message in [({"jsonrpc": "2.0", "error": None},
                                   r"remote initialize for box-a returned a malformed response \(no result and no error\)$"),
                                  ({"jsonrpc": "2.0", "error": {"code": -32602, "message": "unsupported protocol version"}},
                                   r"remote initialize failed for box-a$")]:
            with self.subTest(envelope=envelope):
                box = self.box(init_envelope=envelope)
                bridge = self.bridge(self.target(box))
                self.assertRegex(bridge.error("screenshot", target="box-a"), message)
                self.assertEqual(bridge.close(), 0)
                self.assertEqual(box.methods(), [("POST", "initialize"), ("DELETE", None)])
                self.assertEqual(box.requests[-1].session, "session-1")
                self.assertEqual(box.sessions, set())
                self.assertEqual(box.executed, [])

    def test_session_of_an_initialize_whose_body_fails_is_deleted_once_on_close(self):
        # thornfield-plugins#31: the headers name the session and then the body fails. The bridge records the
        # session before it reads the body, so it ends it at close, with exactly one DELETE, however that fails.
        for how, json_responses, message in [
                ("not JSON", True, r"remote initialize for box-a returned malformed JSON$"),
                ("not JSON", False, r"remote initialize for box-a returned malformed JSON$"),
                # Node's own error for a reply that ends short of its length or last chunk.
                ("cut", True, r"aborted"),
                ("cut", False, r"aborted"),
                ("huge", True, r"MCP response too large from box-a: over 8 MiB"),
                ("huge", False, r"MCP response too large from box-a: over 8 MiB"),
                ("drip", False, r"remote deadline of 1500 ms exceeded for box-a$")]:
            with self.subTest(how=how, json=json_responses):
                fault = {"init_envelope": '{"jsonrpc": "2.0", "id": 1, "result": {'} if how == "not JSON" else {"init_failure": how}
                box = self.box(json_responses=json_responses, **fault)
                bridge = self.bridge(self.target(box), env={"NANOKVM_TIMEOUT_MS": "1500"})
                self.assertRegex(bridge.error("screenshot", target="box-a"), message)
                self.assertEqual(bridge.close(), 0)
                self.assertEqual(box.methods(), [("POST", "initialize"), ("DELETE", None)])
                self.assertEqual((box.requests[-1].session, box.requests[-1].auth), ("session-1", f"Bearer {KEY_A}"))
                self.assertEqual(box.sessions, set())
                self.assertEqual(box.executed, [])

    def test_session_of_a_replaced_entry_is_deleted_on_close(self):
        old = self.box()
        new = self.box(cert="b", api_key=KEY_B)
        bridge = self.bridge(self.target(old))
        bridge.call("screenshot", target="box-a")
        bridge.write([self.target(new, key=KEY_B, cert="b", key_name="box-a-new.key")])
        bridge.call("screenshot", target="box-a")
        self.assertEqual(bridge.close(), 0)
        self.assertEqual((old.requests[-1].method, old.requests[-1].session, old.requests[-1].auth),
                         ("DELETE", "session-1", f"Bearer {KEY_A}"))
        self.assertEqual(new.requests[-1].method, "DELETE")
        self.assertEqual((old.sessions, new.sessions), (set(), set()))


class Envelopes(Case):
    """A reply to a tools/call whose answer is not one well-formed JSON-RPC 2.0 response says neither that the
    box carried the input out nor that it failed. The bridge refuses it, never sends the input again, and
    names the input so the operator looks at the screen before acting again."""

    def refused(self, what, transports=("sse", "json"), **faults):
        for transport in transports:
            with self.subTest(transport=transport):
                box = self.box(json_responses=transport == "json", **faults)
                bridge = self.bridge(self.target(box))
                bridge.tools()
                answer = bridge.call("click_mouse", target="box-a", button="left")
                self.assertNotIn("result", answer)
                self.assertRegex(answer.get("error", {}).get("message", ""),
                                 "^remote tools/call for box-a " + re.escape(what) + unknown("click_mouse"))
                self.assertEqual(box.executed, [("click_mouse", {"button": "left"})])
                self.assertEqual([m for m in box.methods() if m[1] == "tools/call"], [("POST", "tools/call")])
                self.assertEqual(box.initializations, 1)

    def test_null_error_without_a_result_in_json(self):
        # The review's case: the call's id, "error": null and no result became a local "result": {}.
        self.refused("returned a malformed response (no result and no error)", ["json"],
                     envelope={"jsonrpc": "2.0", "error": None})

    def test_null_error_without_a_result_in_sse(self):
        self.refused("returned a malformed response (no result and no error)", ["sse"],
                     envelope={"jsonrpc": "2.0", "error": None})

    def test_neither_a_result_nor_an_error(self):
        self.refused("returned a malformed response (no result and no error)", envelope={"jsonrpc": "2.0"})

    def test_a_result_and_an_error(self):
        for result in ({"content": []}, None):
            with self.subTest(result=result):
                self.refused("returned a malformed response (both a result and an error)",
                             envelope={"jsonrpc": "2.0", "result": result, "error": {"code": -32603, "message": "failed"}})

    def test_a_result_and_a_null_error_in_json(self):
        # 🪨's case on #30: a result beside "error": null was taken as success. Both members present is malformed.
        self.refused("returned a malformed response (both a result and an error)", ["json"],
                     envelope={"jsonrpc": "2.0", "result": {"content": []}, "error": None})

    def test_a_result_and_a_null_error_in_sse(self):
        self.refused("returned a malformed response (both a result and an error)", ["sse"],
                     envelope={"jsonrpc": "2.0", "result": {"content": []}, "error": None})

    def test_an_error_that_is_not_an_object_with_an_integer_code(self):
        for error in ("failed", 0, False, [], {"message": "failed"}, {"code": "-32603", "message": "failed"},
                      {"code": 1.5, "message": "failed"}):
            with self.subTest(error=error):
                self.refused("returned a malformed response (an error that is not an object with an integer code)",
                             envelope={"jsonrpc": "2.0", "error": error})

    def test_a_version_other_than_2_0(self):
        result = {"content": [{"type": "text", "text": '{"ok":true}'}], "structuredContent": {"ok": True}}
        for version in ({}, {"jsonrpc": "1.0"}, {"jsonrpc": 2.0}, {"jsonrpc": None}):
            with self.subTest(version=version):
                self.refused('returned a malformed response (jsonrpc is not "2.0")', envelope={**version, "result": result})

    def test_a_result_that_is_not_an_object(self):
        # Every MCP result is an object. A null one became the same local "result": {}.
        for result in (None, [], "ok", True, 0):
            with self.subTest(result=result):
                self.refused("returned a malformed response (a result that is not an object)",
                             envelope={"jsonrpc": "2.0", "result": result})

    def test_a_second_answer_with_the_same_id(self):
        # Only a stream can carry two. The first says the click happened, the second that it failed.
        self.refused("returned a malformed response (more than one response)", ["sse"],
                     second_answer={"error": {"code": -32603, "message": "failed"}})

    def test_answer_that_is_not_json(self):
        self.refused("returned malformed JSON", envelope='{"jsonrpc": "2.0", "id": ')


class Statuses(Case):
    def test_rejected_key(self):
        box = self.box(api_key=KEY_B)
        bridge = self.bridge(self.target(box))
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"box-a rejected the API key \(HTTP 401\)")
        self.assertEqual(box.methods(), [("POST", "initialize")])
        self.assertNotIn(KEY_A, bridge.output)

    def test_disabled_mcp_service(self):
        box = self.box(mcp_disabled=True)
        bridge = self.bridge(self.target(box))
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"box-a refused MCP access \(HTTP 403\)")
        self.assertEqual(len(box.requests), 1)

    def test_other_status(self):
        box = self.box(status=500)
        bridge = self.bridge(self.target(box))
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"remote HTTP 500 for box-a")
        self.assertEqual(len(box.requests), 1)

    def test_response_too_large(self):
        box = self.box(huge=True)
        bridge = self.bridge(self.target(box))
        bridge.tools()
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"MCP response too large")


class Deadlines(Case):
    def test_box_that_never_answers_tls(self):
        box = self.silent_box()
        bridge = self.bridge(self.target(box), env={"NANOKVM_TIMEOUT_MS": "300"})
        started = time.monotonic()
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"remote deadline of 300 ms exceeded for box-a")
        self.assertLess(time.monotonic() - started, 4)

    def test_box_that_keeps_dripping_bytes(self):
        box = self.box(drip=True)
        bridge = self.bridge(self.target(box), env={"NANOKVM_TIMEOUT_MS": "500"})
        bridge.tools()
        started = time.monotonic()
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"remote deadline of 500 ms exceeded for box-a")
        self.assertLess(time.monotonic() - started, 4)

    def test_box_past_its_deadline_frees_the_queue(self):
        dark = self.silent_box()
        live = self.box(cert="b", api_key=KEY_B)
        bridge = self.bridge(self.target(dark), self.target(live, name="box-b", key=KEY_B, cert="b"),
                             env={"NANOKVM_TIMEOUT_MS": "400"})
        self.assertRegex(bridge.error("screenshot", target="box-a"), r"remote deadline of 400 ms exceeded for box-a")
        self.assertEqual(bridge.call("screenshot", target="box-b")["result"]["content"], [mockbox.IMAGE])


class Tools(Case):
    def test_allowlist_media_and_unknown_target(self):
        box = self.box()
        bridge = self.bridge(self.target(box))
        # Before any listing, the allowlist alone stands between a call and the box.
        self.assertRegex(bridge.error("media_session_create", target="box-a"), r"tool media_session_create is not allowed for box-a")
        self.assertEqual(box.requests, [])
        self.assertNotIn("media_session_create", bridge.tools())
        self.assertRegex(bridge.error("media_session_create", target="box-a"), r"tool media_session_create is not allowed for box-a")
        self.assertRegex(bridge.error("screenshot", target="nope"), r"unknown target")
        self.assertEqual(box.executed, [])
        opted = self.box(cert="b", api_key=KEY_B)
        bridge = self.bridge(self.target(opted, key=KEY_B, cert="b", allow_tools=["screenshot", "media_session_create"]))
        self.assertIn("media_session_create", bridge.tools())
        self.assertIn("result", bridge.call("media_session_create", target="box-a"))

    def test_speaker_read_is_not_bridged(self):
        # NanoKVM-Go 0.2.6 removed speaker_read (CHANGELOG.md); a box that still lists it is not bridged.
        box = self.box(tools=[*mockbox.DEVICE_TOOLS, {"name": "speaker_read", "inputSchema": {"type": "object"}}])
        bridge = self.bridge(self.target(box, allow_tools=["screenshot", "speaker_read"]))
        self.assertIn("error", bridge.request("tools/list"))
        self.assertNothingSent(box, bridge)
        bridge = self.bridge(self.target(box, allow_tools=["screenshot"]))
        self.assertNotIn("speaker_read", bridge.tools())

    def test_tools_the_bridge_does_not_know_are_not_bridged(self):
        # Memory Fabric adds its own tools to a box's MCP endpoint (NanoKVM-Go server/service/ai/memfab_bridge.go,
        # memfab/internal/mcp/http.go), some of which read text recognized on the screen.
        extra = [{"name": name, "inputSchema": {"type": "object"}} for name in ("read_memory", "search_captures", "current_context")]
        box = self.box(tools=[*mockbox.DEVICE_TOOLS, *extra])
        bridge = self.bridge(self.target(box))
        self.assertEqual(sorted(bridge.tools()), sorted(["nanokvm_targets", *CONSOLE_TOOLS]))
        self.assertRegex(bridge.error("read_memory", target="box-a"), r"tool read_memory is not allowed for box-a")
        self.assertEqual(box.executed, [])

    def test_many_boxes_share_one_schema_with_their_own_sessions_and_keys(self):
        a = self.box()
        b = self.box(cert="b", api_key=KEY_B)
        bridge = self.bridge(self.target(a), self.target(b, name="box-b", key=KEY_B, cert="b"))
        self.assertEqual(bridge.tools()["screenshot"]["inputSchema"]["properties"]["target"]["enum"], ["box-a", "box-b"])
        self.assertIn("result", bridge.call("screenshot", target="box-b"))
        self.assertEqual((a.initializations, b.initializations), (1, 1))
        self.assertEqual(a.executed, [])
        self.assertTrue(all(r.auth == f"Bearer {KEY_A}" for r in a.requests))
        self.assertTrue(all(r.auth == f"Bearer {KEY_B}" for r in b.requests))
        self.assertNotIn(KEY_B, bridge.output)

    def test_inventory_stays_listed_when_every_box_fails_discovery(self):
        box = self.box(cert="a")
        bridge = self.bridge(self.target(box, cert="b"))
        self.assertEqual(list(bridge.tools()), ["nanokvm_targets"])
        self.assertStderr(bridge, r"tools/list failed for box-a: SPKI pin mismatch")
        inventory = json.loads(bridge.call("nanokvm_targets")["result"]["content"][0]["text"])
        self.assertEqual([entry["name"] for entry in inventory], ["box-a"])
        self.assertNothingSent(box, bridge)

    def test_mixed_boxes_list_each_tool_for_the_boxes_that_offer_and_allow_it(self):
        schemas = {tool["name"]: tool for tool in mockbox.DEVICE_TOOLS}
        a = self.box(tools=[schemas["screenshot"]])
        b = self.box(cert="b", api_key=KEY_B, tools=[schemas["screenshot"], schemas["move_mouse"]])
        c = self.box(api_key=KEY_C)
        bridge = self.bridge(self.target(a, allow_tools=["screenshot"]),
                             self.target(b, name="box-b", key=KEY_B, cert="b", allow_tools=["screenshot", "move_mouse"]),
                             self.target(c, name="box-c", key=KEY_C, allow_tools=["move_mouse"]))
        tools = bridge.tools()
        self.assertEqual(sorted(tools), ["move_mouse", "nanokvm_targets", "screenshot"])
        self.assertEqual(tools["screenshot"]["inputSchema"]["properties"]["target"]["enum"], ["box-a", "box-b"])
        self.assertEqual(tools["move_mouse"]["inputSchema"]["properties"]["target"]["enum"], ["box-b", "box-c"])

    def test_conflicting_schemas_list_a_box_only_where_its_schema_matches(self):
        move = next(tool for tool in mockbox.DEVICE_TOOLS if tool["name"] == "move_mouse")
        other = {"name": "move_mouse", "inputSchema": {"type": "object", "properties": {"position": {"type": "string"}}}}
        reordered = {"name": "move_mouse", "inputSchema": dict(reversed(list(move["inputSchema"].items())))}
        a = self.box(tools=[move])
        b = self.box(cert="b", api_key=KEY_B, tools=[other])
        c = self.box(api_key=KEY_C, tools=[reordered])
        bridge = self.bridge(self.target(a), self.target(b, name="box-b", key=KEY_B, cert="b"),
                             self.target(c, name="box-c", key=KEY_C))
        self.assertEqual(bridge.tools()["move_mouse"]["inputSchema"]["properties"]["target"]["enum"], ["box-a", "box-c"])
        self.assertStderr(bridge, r"move_mouse on box-b has a different input schema from box-a; not listed there")
        self.assertRegex(bridge.error("move_mouse", target="box-b", mode="absolute", x=0.5, y=0.5), r"was not listed for box-b")
        self.assertEqual(b.executed, [])
        self.assertIn("result", bridge.call("move_mouse", target="box-c", mode="absolute", x=0.5, y=0.5))

    def test_box_that_failed_discovery_is_refused_without_contact(self):
        live = self.box()
        dark = self.silent_box()
        bridge = self.bridge(self.target(live), self.target(dark, name="box-b"), env={"NANOKVM_TIMEOUT_MS": "400"})
        self.assertEqual(bridge.tools()["screenshot"]["inputSchema"]["properties"]["target"]["enum"], ["box-a"])
        self.assertStderr(bridge, r"tools/list failed for box-b: remote deadline of 400 ms exceeded")
        started = time.monotonic()
        self.assertRegex(bridge.error("screenshot", target="box-b"), r"was not listed for box-b")
        self.assertLess(time.monotonic() - started, 0.3)
        self.assertIn("result", bridge.call("screenshot", target="box-a"))


class Package(Case):
    def test_manifests_start_the_bridge(self):
        with open(os.path.join(PLUGIN, ".mcp.json")) as fh:
            claude = json.load(fh)["mcpServers"]["nanokvm-console"]
        self.assertEqual(claude["command"], "${CLAUDE_PLUGIN_ROOT}/scripts/nanokvm-mcp")
        with open(os.path.join(PLUGIN, "mcp.json")) as fh:
            portable = json.load(fh)["mcpServers"]["nanokvm-console"]
        self.assertEqual((portable["type"], portable["command"]), ("stdio", "./scripts/nanokvm-mcp"))
        script = os.path.join(PLUGIN, "scripts", "nanokvm-mcp")
        self.assertTrue(os.stat(script).st_mode & stat.S_IXUSR)
        with open(script) as fh:
            self.assertEqual(fh.readline(), "#!/usr/bin/env node\n")

    def test_readme_gives_the_pin_pipeline_the_tests_use(self):
        with open(os.path.join(PLUGIN, "README.md")) as fh:
            self.assertIn(mockbox.PIN_PIPELINE, fh.read())


if __name__ == "__main__":
    unittest.main()
