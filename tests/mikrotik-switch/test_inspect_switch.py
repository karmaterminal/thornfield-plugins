"""Exercise the actual helper entry point with an SSH double and no live switch."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "plugins/mikrotik-switch/skills/mikrotik-switch/scripts/inspect_switch.py"
MARKER = "mikrotik-switch-query-complete"
FAKE_SSH = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ['SSH_CALLS'], 'a') as log:
    print(json.dumps(sys.argv[1:]), file=log)
sys.stdout.write(os.environ['SSH_REPLY'])
sys.stderr.write(os.environ.get('SSH_DIAGNOSTIC', ''))
sys.exit(int(os.environ['SSH_STATUS']))
"""


class InspectSwitchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        ssh = self.directory / "ssh"
        ssh.write_text(FAKE_SSH)
        ssh.chmod(0o755)
        self.log = self.directory / "calls"

    def run_cli(self, host, topic, reply="", status=0, diagnostic=""):
        env = dict(os.environ, PATH=str(self.directory) + os.pathsep + os.environ["PATH"],
                   SSH_CALLS=str(self.log), SSH_REPLY=reply, SSH_STATUS=str(status), SSH_DIAGNOSTIC=diagnostic)
        return subprocess.run([sys.executable, str(SCRIPT), host, topic], env=env,
                              capture_output=True, text=True)

    def calls(self):
        return [json.loads(row) for row in self.log.read_text().splitlines()]

    def test_link_snapshot(self):
        result = self.run_cli("crs312-read", "links", f"rate: 10Gbps\r\n{MARKER}\r\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("rate: 10Gbps", result.stdout)
        self.assertNotIn(MARKER, result.stdout)
        [call] = self.calls()
        self.assertEqual(call[-3:-1], ["--", "crs312-read"])
        self.assertTrue(call[-1].startswith("/interface ethernet monitor [find] once;"))
        for option in ("StrictHostKeyChecking=yes", "BatchMode=yes", "ClearAllForwardings=yes"):
            self.assertIn(option, call)

    def test_identity_reads_both_properties(self):
        result = self.run_cli("switch-1", "identity", MARKER + "\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [call[-1].split(";", 1)[0] for call in self.calls()]
        self.assertEqual(commands, ["/system identity print", "/system resource print"])

    def test_cli_error_with_zero_ssh_exit_stops_topic(self):
        result = self.run_cli("switch-1", "bridge", "failure: permission denied\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.calls()), 1)
        self.assertIn("permission denied", result.stdout)
        self.assertIn("Incomplete", result.stderr)

    def test_cli_diagnostic_trumps_trailing_marker(self):
        result = self.run_cli("switch-1", "identity", f"bad command name resource\n{MARKER}\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.calls()), 1)

    def test_ssh_error_trumps_marker(self):
        result = self.run_cli("switch-1", "ports", MARKER + "\n", status=255)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ssh exit 255", result.stderr)

    def test_empty_table_may_complete(self):
        result = self.run_cli("switch-1", "bonding", MARKER + "\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_metadata_projection(self):
        rows = {
            "scripts": dict(name="discord-send", owner="admin", policy="read;test",
                            **{"dont-require-permissions": "false", "run-count": "2"}),
            "scheduler": dict(name="once", disabled="false", policy="read;write;test", interval="00:00:00",
                              **{"start-date": "2026-12-03", "start-time": "15:14:00", "run-count": "0", "next-run": ""}),
            "netwatch": dict(name="peer-a-icmp", host="192.0.2.31", type="icmp", disabled="false", status="up", since="", interval="30s"),
            "api": dict(name="api-ssl", port="8729", disabled="true"),
            "snmp": {"security": "private", "addresses": "192.0.2.9/32", "read-access": "true",
                     "write-access": "false", "authentication-protocol": "SHA256", "encryption-protocol": "AES",
                     "agent-enabled": "true"},
        }
        for topic, row in rows.items():
            with self.subTest(topic=topic):
                result = self.run_cli("switch", topic, json.dumps(row) + "\n" + MARKER)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout.splitlines()[1]), row)
                remote = self.calls()[-1][-1]
                for field in ("source", "on-event", "up-script", "down-script", "test-script",
                              "authentication-password", "encryption-password", "comment", "print detail"):
                    self.assertNotIn(field, remote)
                if topic == "snmp":
                    self.assertNotIn("get $entry name", remote)

    def test_unexpected_metadata_or_diagnostic_is_withheld(self):
        secret = "https://example.invalid/api/webhooks/test/private"
        for reply, status in [(secret, 0), (json.dumps({"source": secret}) + "\n" + MARKER, 0),
                              ("", 255)]:
            with self.subTest(status=status, reply_type=reply[:1]):
                result = self.run_cli("switch", "scripts", reply, status, secret)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(secret, result.stdout + result.stderr)

    def test_url_in_freeform_name_is_withheld(self):
        secret = "https://example.invalid/api/webhooks/test/private"
        row = dict(name=secret, port="8729", disabled="false")
        result = self.run_cli("switch", "api", json.dumps(row) + "\n" + MARKER)
        self.assertEqual(result.returncode, 0)
        self.assertIn("[withheld]", result.stdout)
        self.assertNotIn(secret, result.stdout + result.stderr)

    def test_untrusted_host_or_freeform_command_never_reaches_ssh(self):
        for host, topic in [("-oProxyCommand=false", "ports"), ("switch;bad", "bridge"),
                            ("switch-1", "/system reboot")]:
            with self.subTest(host=host, topic=topic):
                self.assertNotEqual(self.run_cli(host, topic).returncode, 0)
                self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
