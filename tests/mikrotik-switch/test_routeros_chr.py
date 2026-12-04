"""Optional behavioral test: MIKROTIK_TEST_CHR must name a disposable CHR SSH alias."""

import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
import uuid

ASSETS = (Path(__file__).resolve().parents[2] / "plugins/mikrotik-switch"
          / "skills/mikrotik-switch/assets")
ALIAS = os.environ.get("MIKROTIK_TEST_CHR")
OPTIONS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes"]


@unittest.skipUnless(ALIAS, "set MIKROTIK_TEST_CHR to a disposable CHR SSH alias")
class RouterOSScriptTest(unittest.TestCase):
    def ros(self, code):
        result = subprocess.run(["ssh", "-nT", *OPTIONS, "--", ALIAS, code + '; :put "test-complete"'],
                                capture_output=True, text=True, timeout=20, check=True)
        lines = result.stdout.strip().splitlines()
        self.assertTrue(lines and lines[-1] == "test-complete", "RouterOS did not finish the fixture command")
        return "\n".join(lines[:-1]).strip()

    def setUp(self):
        self.assertRegex(ALIAS, r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
        self.assertRegex(self.ros(":put [/system/resource/get board-name]"), r"^CHR(?: |$)")
        self.prefix = "fixture" + uuid.uuid4().hex[:12]

    def upload(self, source):
        filename = self.prefix + ".rsc"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / filename
            path.write_text(source)
            subprocess.run(["sftp", *OPTIONS, "-b", "-", ALIAS], input=f'put "{path}" {filename}\n',
                           capture_output=True, text=True, timeout=20, check=True)
        self.addCleanup(self.ros, f'/file/remove [find where name="{filename}"]')
        self.ros(f"/import file-name={filename} verbose=yes dry-run")
        return filename

    def test_one_shot_cleanup_after_success_failure_and_policy_denial(self):
        loader = self.prefix + "-loader"
        job = self.prefix + "-job"
        delivered = self.prefix + "-delivered"
        warning = self.prefix + "-unconfirmed"
        code = (ASSETS / "discord-oneshot.rsc").read_text()
        code = (code.replace("discord-oneshot-test", job).replace("discord-send", loader)
                .replace("discordSend", self.prefix + "Send")
                .replace("switch-notify: delivery unconfirmed", warning))
        filename = self.upload(code)
        remove_loader = f'/system/script/remove [find where name="{loader}"]'
        self.addCleanup(self.ros, remove_loader)
        self.addCleanup(self.ros, f'/system/scheduler/remove [find where name="{job}"]')
        for case, body, policy, event in [
                ("success", f':log info "{delivered}"', "read,test", delivered),
                ("sender error", ':error "intentional failure"', "read,test", warning),
                ("denied policy", f':log info "{delivered}"', "read,write,policy,test", warning)]:
            with self.subTest(case=case):
                self.ros(remove_loader)
                self.ros(f"/system/script/add name={loader} policy={policy} "
                         f"source={{:global {self.prefix}Send do={{{body}}}}}")
                before = self.ros(f':put [:len [/log/find where message="{event}"]]')
                self.ros(f"/import file-name={filename}")
                occurrence = f':put [:len [/system/scheduler/find where name="{job}"]]'
                self.assertEqual(self.ros(occurrence), "1")
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and self.ros(occurrence) != "0":
                    time.sleep(1)
                self.assertEqual(self.ros(occurrence), "0")
                after = self.ros(f':put [:len [/log/find where message="{event}"]]')
                self.assertEqual(int(after), int(before) + 1)
        self.assertEqual(self.ros(f':put [:len [/log/find where message="{delivered}"]]'), "1")


    def test_netwatch_transitions(self):
        peer = "192.0.2.31"
        assigned = self.ros(f':put [:len [/ip/address/find where address="{peer}/32"]]')
        self.assertEqual(assigned, "0", "the fixture needs an unused documentation address")
        row = f'[find where name="{self.prefix}"]'
        addr = f'[find where interface="{self.prefix}"]'
        code = (ASSETS / "peer-watch.rsc").read_text().replace("peer-a-icmp", self.prefix)
        code = code.replace("switch-watch:", self.prefix + ":")
        filename = self.upload(code)
        self.ros(f"/interface/bridge/add name={self.prefix}")
        self.addCleanup(self.ros, "/interface/bridge/remove " + row)
        self.ros(f"/ip/address/add address={peer}/32 interface={self.prefix}")
        self.addCleanup(self.ros, "/ip/address/remove " + addr)
        self.ros(f"/import file-name={filename}")
        self.addCleanup(self.ros, "/tool/netwatch/remove " + row)
        self.assertEqual(self.ros(f":put [/tool/netwatch/get {row} disabled]"), "true")
        self.ros(f"/tool/netwatch/set {row} interval=4s start-delay=1s startup-delay=1s disabled=no")

        def wait_for(status):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.ros(f":put [/tool/netwatch/get {row} status]") == status:
                    return
                time.sleep(1)
            self.fail(f"probe did not reach {status}")

        wait_for("up")
        self.ros("/ip/address/disable " + addr)
        wait_for("down")
        time.sleep(6)  # Let another failed test complete before recovery.
        self.ros("/ip/address/enable " + addr)
        wait_for("up")
        events = self.ros(f'/log/print without-paging where message~"^{self.prefix}:"')
        self.assertEqual(events.count("cannot reach"), 1)
        self.assertEqual(events.count("received=0/4"), 1)
        self.assertEqual(events.count("again"), 1)


if __name__ == "__main__":
    unittest.main()
