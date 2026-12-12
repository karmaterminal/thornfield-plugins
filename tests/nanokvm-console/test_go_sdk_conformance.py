"""Opt-in: the bridge against a server built on the MCP SDK release NanoKVM-Go pins (go-sdk v1.6.1).

The mock boxes in test_nanokvm_mcp.py follow that SDK as read from its source. This test checks the
reading: it builds go-sdk-server/ (see its main.go), confirms the SDK lists the tool schemas in
device-tools.json and answers on the wire as mockbox.py does, then runs the bridge through a call, a
server restart and a shutdown against it.

Set NANOKVM_TEST_GO_SDK=1 to run it. It needs Go (GOTOOLCHAIN may fetch 1.25 or later) and, the
first time, network access for the Go modules go.sum pins.
"""

import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mockbox  # noqa: E402
import test_nanokvm_mcp as suite  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "go-sdk-server")
KEY = suite.KEY_A
INIT = {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}


def without_descriptions(value):
    if isinstance(value, dict):
        return {k: without_descriptions(v) for k, v in value.items() if k != "description"}
    if isinstance(value, list):
        return [without_descriptions(v) for v in value]
    return value


@unittest.skipUnless(os.environ.get("NANOKVM_TEST_GO_SDK"), "set NANOKVM_TEST_GO_SDK=1 (needs Go and Go modules)")
class GoSdkConformance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not suite.NODE or not shutil.which("go"):
            raise unittest.SkipTest("node and go are required")
        cls.dir = tempfile.mkdtemp(prefix="nanokvm-go-sdk-")
        cls.addClassCleanup(shutil.rmtree, cls.dir, True)
        cls.binary = os.path.join(cls.dir, "server")
        subprocess.run(["go", "build", "-mod=readonly", "-o", cls.binary, "."], cwd=SERVER, check=True)
        cls.cert = mockbox.make_cert(cls.dir, "box")
        cls.api_key_file = os.path.join(cls.dir, "api.key")
        with open(cls.api_key_file, "w") as fh:
            fh.write(KEY)

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="nanokvm-go-sdk-test-")
        self.addCleanup(temp.cleanup)
        self.tmp = temp.name
        self.log = os.path.join(self.tmp, "server.log")

    def start(self, address="127.0.0.1:0"):
        server = subprocess.Popen([self.binary, "-addr", address, "-cert", self.cert[0], "-key", self.cert[1],
                                   "-api-key-file", self.api_key_file, "-log", self.log],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.addCleanup(self.stop, server)
        return server, server.stdout.readline().strip()

    @staticmethod
    def stop(server):
        if server.poll() is None:
            server.terminate()
            server.wait()
        server.stdout.close()

    def entries(self):
        with open(self.log) as fh:
            return [json.loads(line) for line in fh]

    def raw(self, address, method="POST", message=None, session=None, key=KEY):
        # Checked against the box's own certificate; its name is localhost, not the address.
        context = ssl.create_default_context(cafile=self.cert[0])
        context.check_hostname = False
        host, port = address.rsplit(":", 1)
        conn = http.client.HTTPSConnection(host, int(port), context=context, timeout=10)
        headers = {"Accept": "application/json, text/event-stream"}
        if message is not None:
            headers["Content-Type"] = "application/json"
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if session:
            headers["Mcp-Session-Id"] = session
        conn.request(method, "/api/mcp", json.dumps(message) if message is not None else None, headers)
        response = conn.getresponse()
        body = response.read().decode()
        conn.close()
        return response.status, response.getheader("Content-Type") or "", response.getheader("Mcp-Session-Id"), body

    @staticmethod
    def event(body):
        [data] = [line[5:].strip() for line in body.splitlines() if line.startswith("data:")]
        return json.loads(data)

    def test_sdk_lists_the_fixture_schemas_and_answers_as_the_mock_does(self):
        _, address = self.start()
        status, _, _, body = self.raw(address, message={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": INIT}, key=None)
        self.assertEqual((status, json.loads(body)), (401, {"error": "bad key"}))
        self.assertEqual(self.raw(address, message={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, session="none")[0], 404)
        status, kind, _, body = self.raw(address, message={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual((status, kind), (200, "text/event-stream"))
        self.assertRegex(self.event(body)["error"]["message"], r'method "tools/list" is invalid during session initialization')
        status, kind, session, body = self.raw(address, message={"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": INIT})
        self.assertEqual((status, kind), (200, "text/event-stream"))
        self.assertTrue(session)
        self.assertEqual(self.event(body)["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(self.raw(address, message={"jsonrpc": "2.0", "method": "notifications/initialized"}, session=session)[0], 202)
        _, _, _, body = self.raw(address, message={"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, session=session)
        tools = sorted((without_descriptions({"name": t["name"], "inputSchema": t["inputSchema"]})
                        for t in self.event(body)["result"]["tools"]), key=lambda t: t["name"])
        self.assertEqual(tools, mockbox.DEVICE_TOOLS)
        self.assertEqual(self.raw(address, "DELETE", session=session)[0], 204)
        self.assertEqual(self.raw(address, message={"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, session=session)[0], 404)

    def test_bridge_through_a_call_a_restart_and_a_shutdown(self):
        server, address = self.start()
        target = {"name": "box-a", "url": f"https://{address}/api/mcp", "spki_sha256": "sha256//" + self.cert[2],
                  "key_file": os.path.join(self.tmp, "box-a.key")}
        with open(target["key_file"], "w") as fh:
            fh.write(KEY)
        os.chmod(target["key_file"], 0o600)
        bridge = suite.Bridge(self, [target]).start()
        tools = bridge.tools()
        self.assertEqual(sorted(tools), sorted(["nanokvm_targets", *suite.CONSOLE_TOOLS]))
        self.assertEqual(tools["click_mouse"]["inputSchema"]["required"], ["button", "target"])
        self.assertEqual(bridge.call("screenshot", target="box-a")["result"]["content"][0]["mimeType"], "image/jpeg")
        typed = bridge.call("type_text", target="box-a", text="h\N{LATIN SMALL LETTER E WITH ACUTE}llo\n")["result"]["structuredContent"]
        self.assertEqual(typed, {"typed": 5, "skipped": "\N{LATIN SMALL LETTER E WITH ACUTE}", "skippedCount": 1})
        self.assertTrue(bridge.call("move_mouse", target="box-a", mode="absolute", x=640, y=480)["result"]["isError"])
        # A restart loses every session; the bridge's next request gets 404 and is sent once more.
        self.stop(server)
        self.start(address)
        self.assertEqual(bridge.call("press_keys", target="box-a", keys=["Enter"])["result"]["structuredContent"], {"ok": True})
        self.assertEqual(bridge.close(), 0)
        log = self.entries()
        actions = [entry["kind"] for entry in log if entry["kind"] != "http"]
        self.assertEqual(actions, ["screenshot", "type_text", "press_keys"])
        requests = [entry["detail"] for entry in log if entry["kind"] == "http"]
        opened = [i for i, request in enumerate(requests) if request["method"] == "POST" and not request["session"]]
        self.assertEqual(len(opened), 2)
        last = requests[-1]
        self.assertEqual(last["method"], "DELETE")
        self.assertEqual(self.raw(address, message={"jsonrpc": "2.0", "id": 9, "method": "tools/list"}, session=last["session"])[0], 404)


if __name__ == "__main__":
    unittest.main()
