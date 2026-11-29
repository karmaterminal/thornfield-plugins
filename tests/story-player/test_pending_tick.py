"""Crash/retry proof at the injected workload boundary; no live transport."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import hashlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "prototypes/story-player"))
from pending_tick import load_pending, prepare_tick, retry_pending
from timeline import Record, TimelineError, read_timeline, start_timeline
from workload import Binding, Invocation


def fixture():
    source = read_timeline(json.dumps({
        "schema": "thornfield.timeline.v1", "ticks": 2,
        "streams": [
            {"id": "vote", "direction": "listen", "media_type": "text/plain"},
            {"id": "action", "direction": "sing", "media_type": "text/plain"},
            {"id": "smoke", "direction": "sing", "media_type": "text/plain"},
        ],
        "cues": [{"tick": 0, "stream": "action", "prompt": "Speak"}],
    }).encode())
    invocation = Invocation("run:1", source.id, 0,
                            (Binding("vote", "input:vote"),),
                            (Binding("action", "output:actor"), Binding("smoke", "output:air")))
    return source, invocation


class PendingTickTests(unittest.TestCase):
    def test_crash_retry_reopens_exact_outputs_without_reinference(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            events = []
            def receive(binding, tick):
                events.append("receive")
                return (Record(tick, binding.stream, "open"),)
            def infer(frame):
                events.append("infer")
                return (Record(frame.tick, "action", "step"), Record(frame.tick, "smoke", "blue"))
            pending = prepare_tick(source, start_timeline(source), invocation, path,
                                   receive=receive, infer=infer)
            self.assertEqual(events, ["receive", "infer"])
            raw = path.read_bytes()
            sent = []
            def fail_after_first(delivery):
                sent.append(delivery)
                if len(sent) == 2:
                    raise OSError("crash after first send")
            with self.assertRaises(OSError):
                retry_pending(source, invocation, path, send=fail_after_first)
            replay = []
            after = retry_pending(source, invocation, path, send=replay.append)
            self.assertEqual(after, pending.after)
            self.assertEqual(replay, list(pending.deliveries))
            self.assertEqual([s.key for s in sent], [s.key for s in replay])
            self.assertEqual([s.channel for s in replay], ["output:actor", "output:air"])
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(events, ["receive", "infer"])
            with self.assertRaises(TimelineError):
                prepare_tick(source, start_timeline(source), invocation, path,
                             receive=lambda *_: self.fail("received twice"),
                             infer=lambda *_: self.fail("inferred twice"))

    def test_save_failure_sends_nothing_and_never_advances(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            path.write_bytes(b"already saved")
            with self.assertRaises(TimelineError):
                prepare_tick(source, start_timeline(source), invocation, path,
                             receive=lambda *_: self.fail("received"),
                             infer=lambda *_: self.fail("inferred"))
            with self.assertRaises(TimelineError):
                retry_pending(source, invocation, path, send=lambda *_: self.fail("sent"))

            path.unlink()
            with patch("pending_tick._atomic_create", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    prepare_tick(source, start_timeline(source), invocation, path,
                                 receive=lambda *_: (),
                                 infer=lambda frame: (Record(frame.tick, "action", "step"),))
            self.assertFalse(path.exists())
            with self.assertRaises(FileNotFoundError):
                retry_pending(source, invocation, path, send=lambda *_: self.fail("sent"))

    def test_identity_binding_corruption_and_delivery_tamper_refuse_before_send(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            prepare_tick(source, start_timeline(source), invocation, path,
                         receive=lambda *_: (),
                         infer=lambda frame: (Record(frame.tick, "action", "step"),))
            raw = path.read_bytes()
            bad_invocations = (
                Invocation("other", source.id, 0, invocation.listen, invocation.sing),
                Invocation(invocation.run_id, source.id, 1, invocation.listen, invocation.sing),
                Invocation(invocation.run_id, source.id, 0, invocation.listen,
                           (Binding("action", "output:other"), invocation.sing[1])),
            )
            for bad in bad_invocations:
                with self.subTest(bad=bad), self.assertRaises(TimelineError):
                    retry_pending(source, bad, path, send=lambda *_: self.fail("sent"))
            other_source = read_timeline(source.source_bytes + b" ")
            with self.assertRaises(TimelineError):
                retry_pending(other_source, invocation, path, send=lambda *_: self.fail("sent"))
            for content in (b"{", raw[:-8]):
                path.write_bytes(content)
                with self.assertRaises(TimelineError):
                    retry_pending(source, invocation, path, send=lambda *_: self.fail("sent"))
            envelope = json.loads(raw)
            envelope["body"]["deliveries"][0]["channel"] = "output:other"
            path.write_text(json.dumps(envelope))
            with self.assertRaises(TimelineError):
                retry_pending(source, invocation, path, send=lambda *_: self.fail("sent"))
            # Even a replacement with a recomputed (unkeyed) integrity digest
            # cannot silently widen the snapshotted output binding.
            body = envelope["body"]
            envelope["sha256"] = hashlib.sha256(
                json.dumps(body, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")).encode()).hexdigest()
            path.write_text(json.dumps(envelope))
            with self.assertRaises(TimelineError):
                retry_pending(source, invocation, path, send=lambda *_: self.fail("sent"))
            path.write_bytes(raw)
            self.assertEqual(len(load_pending(source, invocation, path).deliveries), 1)

    def test_delivery_key_binds_source_not_just_run_and_tick(self):
        source, invocation = fixture()
        other = read_timeline(source.source_bytes + b" ")
        other_invocation = Invocation(invocation.run_id, other.id, invocation.tick,
                                      invocation.listen, invocation.sing)
        with tempfile.TemporaryDirectory() as tmp:
            keys = []
            for name, src, inv in (("a", source, invocation), ("b", other, other_invocation)):
                pending = prepare_tick(src, start_timeline(src), inv, Path(tmp) / name,
                                       receive=lambda *_: (),
                                       infer=lambda frame: (Record(frame.tick, "action", "step"),))
                keys.append(pending.deliveries[0].key)
            self.assertNotEqual(*keys)

    def test_idempotent_sink_keeps_one_copy_across_retries(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            pending = prepare_tick(
                source, start_timeline(source), invocation, path,
                receive=lambda *_: (),
                infer=lambda frame: (
                    Record(frame.tick, "action", "step"),
                    Record(frame.tick, "smoke", "blue"),
                ),
            )
            accepted = {}

            def deduplicating_sink(delivery):
                accepted.setdefault(delivery.key, delivery)

            for _ in range(3):
                self.assertEqual(
                    retry_pending(source, invocation, path, send=deduplicating_sink),
                    pending.after,
                )
            self.assertEqual(list(accepted.values()), list(pending.deliveries))
            self.assertEqual(len(accepted), 2)


if __name__ == "__main__":
    unittest.main()
