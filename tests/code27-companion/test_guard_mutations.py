"""Negative controls for code27-companion: remove one guard from a copy of the plugin's scripts, check the copy
still passes the happy path, and check that the guard's own tests now fail. A guard whose removal no test
notices is a guard nothing protects.

Each removal prints a "RED guard removed" line on stderr.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SCRIPTS = os.path.join(ROOT, "plugins", "code27-companion", "skills", "code27-companion", "scripts")
HAPPY_PATH = ["Speech.test_queue", "Board.test_post_note_reminders_and_alarm_then_list"]

# (guard, file under scripts/lib or the code27 program itself, tests that must fail without it,
#  [(text in that file, what replaces it)])
CONTROLS = [
    ("redirect refusal", "device.js", ["Signing.test_redirect_refused"],
     [("if (status >= 300 && status < 400) {", "if (false) {")]),
    ("credential file must be private", "device.js", ["Signing.test_unsafe_credential_file_refused"],
     [("(stat.mode & 0o077) !== 0) throw new Code27Error(`unsafe ${what} file", "false) throw new Code27Error(`unsafe ${what} file")]),
    ("master secret never stored", "device.js", ["Pairing.test_pair_issues_client_credential_and_drops_master"],
     [("session_id: issued.id, secret: issued.secret };", "session_id: issued.id, secret: issued.secret, master: confirmed.local_secret };")]),
    ("pairing code is six digits", "device.js", ["Pairing.test_code_shape_and_expiry"],
     [("!/^[0-9]{6}$/.test(code.trim())", "false")]),
    ("unpair keeps the file when revoking fails", "device.js", ["Pairing.test_unpair_keeps_file_when_revoke_fails_unless_forced"],
     [("else if (!force) throw new Code27Error(", "else if (false) throw new Code27Error(")]),
    ("credential-shaped text hidden", "actions.js", ["Speech.test_say_redacts", "Board.test_board_text_is_redacted"],
     [("for (const pattern of SECRET_PATTERNS) out = out.replace(pattern, HIDDEN);", "")]),
    ("length checked before sending", "actions.js", ["Speech.test_queue_limit_checked_locally"],
     [("if (count(clean) > max) throw", "if (false) throw")]),
    ("no . or .. path segments", "actions.js", ["Control.test_read_and_call_guards"],
     [("seg === '..' || seg === '.'", "false")]),
    ("raw calls stay under data/ and resources/", "actions.js", ["Control.test_read_and_call_guards"],
     [("if (!decoded.startsWith(`${API}/data/`) && !decoded.startsWith(`${API}/resources/`))", "if (false)")]),
    ("tool-integration writes refused", "actions.js", ["Control.test_read_and_call_guards"],
     [("if (verb !== 'GET' && decoded.startsWith(", "if (false && decoded.startsWith(")]),
    ("a raw body with credential-shaped text refused", "actions.js", ["Control.test_call_refuses_credential_shaped_text"],
     [("if (body !== undefined && secretIn(body)) throw", "if (false) throw")]),
    ("a raw path with credential-shaped text refused", "actions.js", ["Control.test_call_refuses_credential_shaped_text"],
     [("if ([full, whole].some(looksSecret)) throw", "if (false) throw")]),
    ("text in a credential-named field refused", "actions.js", ["Control.test_call_refuses_credential_shaped_text"],
     [("(typeof v === 'string' && v !== '' && CREDENTIAL_FIELD.test(k))", "false")]),
    ("hook token file must be private", "events.js", ["Events.test_bridge_agent_hook_and_bad_token_file"],
     [("(stat.mode & 0o077) !== 0) throw new Code27Error(`unsafe hook token file", "false) throw new Code27Error(`unsafe hook token file")]),
    ("a chat turn reaches a hook only once it ends", "events.js", ["Events.test_bridge_openclaw_hook"],
     [("if (event.kind === 'chat_turn' && !['completed', 'failed', 'cancelled'].includes(d.state)) return false;", "")]),
    ("a wake carries no device text", "events.js", ["Events.test_bridge_openclaw_hook"],
     [("const text = kind === 'wake' ? wakeNotice(deviceName, event) : describeEvent(deviceName, event);", "const text = describeEvent(deviceName, event);")]),
    ("a refused hook token stops the bridge", "events.js", ["Events.test_bridge_stops_on_refused_hook_token"],
     [("if (reply.status === 401) throw", "if (false) throw")]),
    ("one re-subscribe timer at a time", "events.js", ["Events.test_topic_errors_do_not_multiply_subscribes"],
     [("      if (nextTimer && nextDue <= due) return;\n", ""),
      ("      if (nextTimer) { clearTimeout(nextTimer); timers.delete(nextTimer); }\n", "")]),
    ("the program exits soon after its work", "code27",
     ["Events.test_watch_exits_when_the_device_ignores_the_close", "Events.test_bridge_stops_when_the_device_ignores_the_close"],
     [("    setTimeout(() => process.exit(), EXIT_GRACE_MS).unref();\n", "")]),
    ("OpenAPI link is https or the page's own origin", "spec.js", ["Spec.test_fetch_refuses_plain_http_elsewhere"],
     [("if (url.protocol !== 'https:' && url.origin !== page.origin) throw", "if (false) throw")]),
    ("board edits send back only writable fields", "board.js", ["Board.test_edit_writes_back_the_whole_record"],
     [("Object.fromEntries(fields.filter((k) => record[k] !== undefined", "Object.fromEntries(Object.keys(record).filter((k) => record[k] !== undefined")]),
    ("a one-time reminder must be in the future", "board.js", ["Board.test_refusals_before_and_from_the_device"],
     [("if (stamp(when) <= stamp(today)) throw", "if (false) throw")]),
    ("note and alarm options kept apart", "board.js", ["Board.test_refusals_before_and_from_the_device"],
     [("if (wrong.length) throw", "if (false) throw")]),
]


def run(tests, script):
    names = [f"test_code27.{test}" for test in tests]
    return subprocess.run([sys.executable, "-W", "ignore::ResourceWarning", "-m", "unittest", *names], cwd=HERE,
                          env={**os.environ, "CODE27_TEST_SCRIPT": script}, capture_output=True, text=True, timeout=300)


@unittest.skipUnless(shutil.which("node") or os.environ.get("CI"), "node not found")
class GuardMutations(unittest.TestCase):
    def test_each_guard_is_held_by_a_test(self):
        for guard, name, tests, edits in CONTROLS:
            with self.subTest(guard=guard), tempfile.TemporaryDirectory(prefix="code27-mutations-") as temp:
                copy = os.path.join(temp, "scripts")
                shutil.copytree(SCRIPTS, copy)
                target = os.path.join(copy, name) if name == "code27" else os.path.join(copy, "lib", name)
                with open(target) as fh:
                    mutant = fh.read()
                for original, replacement in edits:
                    self.assertEqual(mutant.count(original), 1, f"anchor moved in {name}: {original!r}")
                    mutant = mutant.replace(original, replacement)
                with open(target, "w") as fh:
                    fh.write(mutant)
                script = os.path.join(copy, "code27")
                happy = run(HAPPY_PATH, script)
                self.assertEqual(happy.returncode, 0, f"without the {guard} the plugin no longer works:\n{happy.stderr}")
                result = run(tests, script)
                failed = sorted(set(re.findall(r"^(?:FAIL|ERROR): (\w+) \(test_code27\.(\w+)", result.stderr, re.M)))
                self.assertNotEqual(result.returncode, 0, f"removing the {guard} went unnoticed:\n{result.stderr}")
                unmoved = sorted(set(tests) - {f"{cls}.{test}" for test, cls in failed})
                self.assertEqual(unmoved, [], f"removing the {guard} went unnoticed by {unmoved}:\n{result.stderr}")
                print(f"RED guard removed: {guard} -> " + ", ".join(f"{cls}.{test}" for test, cls in failed), file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
