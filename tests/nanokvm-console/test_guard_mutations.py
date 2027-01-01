"""Negative controls for the nanokvm-console bridge: remove one guard from a copy of the bridge, check the
copy still passes the happy path, and check that the guard's own test now fails. A guard whose removal no
test notices is a guard nothing protects.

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
BRIDGE = os.path.join(ROOT, "plugins", "nanokvm-console", "scripts", "nanokvm-mcp")
HAPPY_PATH = "EndToEnd.test_sse_round_trip"

# (guard, tests that must fail without it, [(text in the bridge, what replaces it)])
CONTROLS = [
    ("pin check", ["PinAndTransport.test_wrong_pin_sends_nothing"],
     [("if (actual !== target.pin) throw Error", "if (false) throw Error")]),
    # The pin decides before the HTTP layer gets the socket. Here it gets the socket first and the mismatch
    # closes it a moment later, as a check on the response would.
    ("pin decided before the socket is handed over", ["PinAndTransport.test_wrong_pin_sends_nothing"],
     [("        if (actual !== target.pin) throw Error(`SPKI pin mismatch for ${target.name}: expected ${target.pin}, received ${actual}`);\n"
       "        finish(null, socket);\n",
       "        finish(null, socket);\n"
       "        if (actual !== target.pin) setTimeout(() => socket.destroy(Error(`SPKI pin mismatch for ${target.name}`)), 100);\n")]),
    ("https only", ["PinAndTransport.test_config_refusals_send_nothing"],
     [("if (url.protocol !== 'https:' || ", "if (")]),
    ("no credentials in the URL", ["PinAndTransport.test_config_refusals_send_nothing"],
     [("url.username || url.password || ", "")]),
    ("no query or fragment in the URL", ["PinAndTransport.test_config_refusals_send_nothing"],
     [("url.hash || url.search || ", "")]),
    ("URL path is /api/mcp", ["PinAndTransport.test_config_refusals_send_nothing"],
     [(" || url.pathname !== '/api/mcp') throw Error", ") throw Error")]),
    ("pin is a base64 SHA-256", ["PinAndTransport.test_config_refusals_send_nothing"],
     [("if (typeof pin !== 'string' || !/^[A-Za-z0-9+/]{43}=$/.test(pin) || Buffer.from(pin, 'base64').length !== 32) throw Error",
       "if (typeof pin !== 'string') throw Error")]),
    ("allow_tools names known tools", ["PinAndTransport.test_config_refusals_send_nothing"],
     [("if (!Array.isArray(allow) || allow.some((tool) => !ALL_TOOLS.has(tool))) throw Error",
       "if (!Array.isArray(allow)) throw Error")]),
    ("target names unique and plain", ["PinAndTransport.test_config_refusals_send_nothing",
                                       "PinAndTransport.test_duplicate_target_names_refused"],
     [("!/^[a-zA-Z0-9_-]+$/.test(entry.name) || names.has(entry.name)", "false")]),
    ("only 404 means a lost session", ["Statuses.test_other_status"],
     [("if (status === 404) return reject(session ?", "if (status === 404 || status >= 500) return reject(session ?")]),
    ("redirect refusal", ["PinAndTransport.test_redirect_is_refused_without_contacting_its_location"],
     [("if (status >= 300 && status < 400) return reject(", "if (false) return reject("),
      ("if (status < 200 || status >= 300) return reject(", "if (status < 200) return reject(")]),
    ("key shape", ["KeyFile.test_key_not_shaped_like_a_device_key_refused"],
     [("if (!KEY_SHAPE.test(token)) throw Error", "if (false) throw Error")]),
    ("key mode", ["KeyFile.test_group_or_other_readable_key_refused"],
     [("(stat.mode & 0o077) !== 0", "false")]),
    ("key owner", ["KeyFile.test_key_owned_by_another_user_refused"],
     [("stat.uid !== process.getuid() || ", "")]),
    ("key is a regular file", ["KeyFile.test_key_that_is_not_a_regular_file_refused",
                               "KeyFile.test_fifo_key_refused_without_hanging"],
     [("if (!stat.isFile() || ", "if (")]),
    ("key symlink refusal", ["KeyFile.test_symlinked_key_refused"],
     [("fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK",
       "fs.constants.O_RDONLY | fs.constants.O_NONBLOCK")]),
    ("key FIFO cannot block", ["KeyFile.test_fifo_key_refused_without_hanging"],
     [("fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK", "fs.constants.O_NOFOLLOW")]),
    ("missing key refusal", ["KeyFile.test_missing_key_refused"],
     [("catch { throw Error(`unsafe or missing key file for target ${target.name}`); }",
       "catch { fd = fs.openSync(process.env.NANOKVM_MUTATION_FALLBACK_KEY, fs.constants.O_RDONLY); }")]),
    ("one resend after a 404", ["Sessions.test_second_404_fails"],
     [("if (!error.sessionExpired || attempt === 1) throw error;", "if (!error.sessionExpired) throw error;")]),
    ("a JSON-RPC error is never resent", ["Sessions.test_jsonrpc_error_is_reported_and_never_resent"],
     [("if (!('result' in answer)) throw Error(`remote ${method} failed for ${target.name}: code ${answer.error.code}`);",
       "if (!('result' in answer)) throw Object.assign(Error('session expired'), { sessionExpired: true });")]),
    ("a reply must carry the answer", ["Sessions.test_stream_that_ends_without_the_answer_is_an_error",
                                       "Sessions.test_json_answer_to_another_request_is_an_error"],
     [("if (answers.length === 0) throw refused('returned no response');",
       "if (answers.length === 0) return { result: null };")]),
    ("the answer has the request's id", ["Sessions.test_json_answer_to_another_request_is_an_error"],
     [("message?.id === payload.id && message.method", "message && message.method")]),
    ("the answer is a response", ["Sessions.test_server_request_with_the_same_id_is_not_taken_for_the_answer"],
     [(" && message.method === undefined);", ");")]),
    # The review's finding (#30): an answer with the call's id, "error": null and no result became a local
    # "result": {}. This removes the whole check; the controls after it remove one rule each.
    ("a malformed answer is refused", ["Envelopes.test_null_error_without_a_result_in_json",
                                       "Envelopes.test_null_error_without_a_result_in_sse",
                                       "Envelopes.test_neither_a_result_nor_an_error",
                                       "Envelopes.test_a_result_and_an_error",
                                       "Envelopes.test_an_error_that_is_not_an_object_with_an_integer_code",
                                       "Envelopes.test_a_version_other_than_2_0",
                                       "Envelopes.test_a_result_that_is_not_an_object",
                                       "Envelopes.test_a_second_answer_with_the_same_id",
                                       "Sessions.test_session_of_a_refused_or_failed_initialize_is_deleted_on_close"],
     [("const fault = answers.length > 1 ? 'more than one response' : malformation(answers[0]);",
       "const fault = undefined;")]),
    ("an answer has a result or an error", ["Envelopes.test_null_error_without_a_result_in_json",
                                            "Envelopes.test_null_error_without_a_result_in_sse",
                                            "Envelopes.test_neither_a_result_nor_an_error",
                                            "Sessions.test_session_of_a_refused_or_failed_initialize_is_deleted_on_close"],
     [("if (!failed && !('result' in message)) return", "if (false) return")]),
    ("an answer has not both a result and an error", ["Envelopes.test_a_result_and_an_error",
                                                       "Envelopes.test_a_result_and_a_null_error_in_json",
                                                       "Envelopes.test_a_result_and_a_null_error_in_sse"],
     [("if ('result' in message && 'error' in message) return", "if (false) return")]),
    ("an error is an object with an integer code", ["Envelopes.test_an_error_that_is_not_an_object_with_an_integer_code"],
     [("if (failed && !(isObject(message.error) && Number.isInteger(message.error.code))) return", "if (false) return")]),
    ("an answer is JSON-RPC 2.0", ["Envelopes.test_a_version_other_than_2_0"],
     [("if (message.jsonrpc !== '2.0') return", "if (false) return")]),
    ("a result is an object", ["Envelopes.test_a_result_that_is_not_an_object"],
     [("if (!failed && !isObject(message.result)) return", "if (false) return")]),
    ("one answer per request", ["Envelopes.test_a_second_answer_with_the_same_id"],
     [("answers.length > 1 ? 'more than one response' : malformation(answers[0])", "malformation(answers[0])")]),
    ("a refused reply names the input and its unknown outcome",
     ["Envelopes.test_null_error_without_a_result_in_json", "Envelopes.test_null_error_without_a_result_in_sse",
      "Envelopes.test_neither_a_result_nor_an_error", "Envelopes.test_a_result_and_an_error",
      "Envelopes.test_an_error_that_is_not_an_object_with_an_integer_code", "Envelopes.test_a_version_other_than_2_0",
      "Envelopes.test_a_result_that_is_not_an_object", "Envelopes.test_a_second_answer_with_the_same_id",
      "Envelopes.test_answer_that_is_not_json", "Sessions.test_stream_that_ends_without_the_answer_is_an_error",
      "Sessions.test_json_answer_to_another_request_is_an_error"],
     [(": the outcome of ${payload.params.name} is unknown; take a screenshot before acting again", "")]),
    ("a refused reply is never resent",
     ["Envelopes.test_null_error_without_a_result_in_json", "Envelopes.test_null_error_without_a_result_in_sse",
      "Envelopes.test_neither_a_result_nor_an_error", "Envelopes.test_a_result_and_an_error",
      "Envelopes.test_an_error_that_is_not_an_object_with_an_integer_code", "Envelopes.test_a_version_other_than_2_0",
      "Envelopes.test_a_result_that_is_not_an_object", "Envelopes.test_a_second_answer_with_the_same_id",
      "Envelopes.test_answer_that_is_not_json", "Sessions.test_stream_that_ends_without_the_answer_is_an_error"],
     [("return Error(`remote ${payload.method} for ${target.name} ${what}${unknown}`);",
       "return Object.assign(Error(`remote ${payload.method} for ${target.name} ${what}${unknown}`), { sessionExpired: true });")]),
    ("sessions deleted on close", ["Sessions.test_sessions_are_deleted_when_the_client_closes"],
     [("input.on('close', () => { chain = chain.then(closeSessions).catch(() => {}); });", "")]),
    ("a session is ended only with its own key",
     ["Sessions.test_a_key_file_that_now_holds_another_key_is_not_sent_to_the_old_box"],
     [("  if (openedWith && keyHash !== openedWith) throw Error", "  if (false) throw Error")]),
    ("a half-open session is retired", ["Sessions.test_session_left_half_open_is_deleted_on_close",
                                        "Sessions.test_session_of_a_refused_or_failed_initialize_is_deleted_on_close",
                                        "Sessions.test_session_of_an_initialize_whose_body_fails_is_deleted_once_on_close"],
     [("(id, keyHash) => { opened = { id, target, keyHash }; retired.push(opened); }",
       "(id, keyHash) => { opened = { id, target, keyHash }; }")]),
    # #31: the session was taken from a reply only once its whole body had arrived. Here it is again.
    ("a session is retired before its body is read",
     ["Sessions.test_session_of_an_initialize_whose_body_fails_is_deleted_once_on_close"],
     [("      const named = response.headers['mcp-session-id'];\n      if (named && onSession) onSession(named, keyHash);\n",
       "      const named = response.headers['mcp-session-id'];\n"),
      ("        resolve({ type: ", "        if (named && onSession) onSession(named, keyHash);\n        resolve({ type: ")]),
    ("a session set up leaves the retired list", ["Sessions.test_sessions_are_deleted_when_the_client_closes"],
     [("  if (at !== -1) retired.splice(at, 1);\n", "")]),
    ("a replaced entry's session is retired", ["Sessions.test_session_of_a_replaced_entry_is_deleted_on_close"],
     [("if (cached && !current) { sessions.delete(target.name); retired.push(cached); }",
       "if (cached && !current) { sessions.delete(target.name); }")]),
    ("a 404 without a session is no endpoint", ["Sessions.test_404_without_a_session_is_not_a_lost_session"],
     [("if (status === 404) return reject(session ?", "if (status === 404) return reject(true ?")]),
    ("a response has a result or an error", ["EndToEnd.test_jsonrpc_error_codes"],
     [("reply({ id: message.id, result: result ?? {} })", "reply({ id: message.id, result })")]),
    ("401 and 403 messages", ["Statuses.test_rejected_key", "Statuses.test_disabled_mcp_service"],
     [("if (STATUS_ERRORS[status]) return reject(", "if (false) return reject(")]),
    ("response size cap", ["Statuses.test_response_too_large"],
     [("if (size > MAX_RESPONSE_BYTES)", "if (false)")]),
    ("request deadline", ["Deadlines.test_box_that_never_answers_tls", "Deadlines.test_box_that_keeps_dripping_bytes",
                          "Sessions.test_a_box_that_never_answers_the_delete_costs_one_deadline"],
     [("    }, TIMEOUT_MS);\n", "    }, 2147483647);\n")]),
    ("tool allowlist", ["Tools.test_allowlist_media_and_unknown_target",
                        "Tools.test_tools_the_bridge_does_not_know_are_not_bridged"],
     [("if (!target.allow.has(name) || !ALL_TOOLS.has(name)) throw Error", "if (false) throw Error")]),
    ("unknown target refusal", ["Tools.test_allowlist_media_and_unknown_target"],
     [("const target = targets.find((candidate) => candidate.name === args.target);",
       "const target = targets.find((candidate) => candidate.name === args.target) || targets[0];")]),
    ("speaker_read not bridged", ["Tools.test_speaker_read_is_not_bridged"],
     [("'media_session_status', 'media_session_help']);", "'media_session_status', 'media_session_help', 'speaker_read']);")]),
    ("schema comparison", ["Tools.test_conflicting_schemas_list_a_box_only_where_its_schema_matches"],
     [("if (canonical(tools.find((tool) => tool.name === name).inputSchema) === shape)", "if (true)")]),
    ("listed-box gate", ["Tools.test_conflicting_schemas_list_a_box_only_where_its_schema_matches",
                         "Tools.test_box_that_failed_discovery_is_refused_without_contact"],
     [("    if (listed && !listed.get(name)?.has(target.name)) throw Error", "    if (false) throw Error")]),
]


def run(tests, script, env):
    names = [f"test_nanokvm_mcp.{test}" for test in tests]
    return subprocess.run([sys.executable, "-W", "ignore::ResourceWarning", "-m", "unittest", *names], cwd=HERE,
                          env={**env, "NANOKVM_TEST_SCRIPT": script}, capture_output=True, text=True, timeout=300)


@unittest.skipUnless(shutil.which("node") or os.environ.get("CI"), "node not found")
class GuardMutations(unittest.TestCase):
    def test_each_guard_is_held_by_a_test(self):
        with open(BRIDGE) as fh:
            source = fh.read()
        with tempfile.TemporaryDirectory(prefix="nanokvm-mutations-") as temp:
            fallback = os.path.join(temp, "fallback.key")
            with open(fallback, "w") as fh:
                fh.write("nag_mcp_" + ("testonly-a-" * 4)[:43])
            os.chmod(fallback, 0o600)
            env = {**os.environ, "NANOKVM_MUTATION_FALLBACK_KEY": fallback}
            for guard, tests, edits in CONTROLS:
                with self.subTest(guard=guard):
                    mutant = source
                    for original, replacement in edits:
                        self.assertEqual(mutant.count(original), 1, f"anchor moved: {original!r}")
                        mutant = mutant.replace(original, replacement)
                    script = os.path.join(temp, "nanokvm-mcp")
                    with open(script, "w") as fh:
                        fh.write(mutant)
                    happy = run([HAPPY_PATH], script, env)
                    self.assertEqual(happy.returncode, 0, f"without the {guard} the bridge no longer works:\n{happy.stderr}")
                    result = run(tests, script, env)
                    failed = sorted(set(re.findall(r"^(?:FAIL|ERROR): (\w+) \(test_nanokvm_mcp\.(\w+)", result.stderr, re.M)))
                    self.assertNotEqual(result.returncode, 0, f"removing the {guard} went unnoticed:\n{result.stderr}")
                    self.assertTrue(failed, f"removing the {guard} failed for no test:\n{result.stderr}")
                    unmoved = sorted(set(tests) - {f"{cls}.{test}" for test, cls in failed})
                    self.assertEqual(unmoved, [], f"removing the {guard} went unnoticed by {unmoved}:\n{result.stderr}")
                    reason = re.search(r"^(\w+(?:Error|Exception)): (.*)$", result.stderr, re.M)
                    print(f"RED guard removed: {guard} -> " + ", ".join(f"{cls}.{test}" for test, cls in failed)
                          + (f" [{reason.group(1)}: {reason.group(2)[:140]}]" if reason else ""), file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
