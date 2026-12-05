"""Crash/retry proof at the injected workload boundary; no live transport."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import hashlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "prototypes/story-player"))
from pending_tick import (DeliveryReceipt, delivery_payload_sha256, load_pending,
                          prepare_tick, retry_pending, settle_pending)
from local_delivery_sink import LocalDeliverySink, drive_local_pending
from timeline import (Record, TimelineError, advance_timeline, dump_timeline_take,
                      read_timeline, start_timeline)
from workload import Binding, Delivery, Invocation


def fixture():
    source = read_timeline(json.dumps({
        "schema": "thornfield.timeline.v1", "ticks": 2,
        "streams": [
            {"id": "vote", "direction": "listen", "media_type": "text/plain"},
            {"id": "unbound", "direction": "listen", "media_type": "text/plain"},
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
    def test_offline_driver_recovers_lost_ack_before_settlement(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            sink_path = Path(tmp) / "sink.sqlite"
            pending = prepare_tick(source, start_timeline(source), invocation, path,
                                   receive=lambda *_: (), infer=lambda frame: (
                                       Record(frame.tick, "action", "step"),
                                       Record(frame.tick, "smoke", "blue")))

            class LostFirstAck(LocalDeliverySink):
                def put(self, delivery):
                    receipt = super().put(delivery)
                    raise OSError("acknowledgement lost")

            sink = LostFirstAck(sink_path)
            try:
                with self.assertRaisesRegex(OSError, "acknowledgement lost"):
                    drive_local_pending(source, invocation, path, sink)
            finally:
                sink.close()
            self.assertFalse(path.with_name("pending.json.settled").exists())

            reopened = LocalDeliverySink(sink_path)
            try:
                self.assertEqual(reopened.receipt(pending.deliveries[0]),
                                 DeliveryReceipt(pending.deliveries[0].key,
                                                 delivery_payload_sha256(pending.deliveries[0])))
                self.assertEqual(drive_local_pending(source, invocation, path, reopened),
                                 pending.after)
                with patch.object(reopened, "receipt", side_effect=AssertionError("queried")), \
                     patch.object(reopened, "put", side_effect=AssertionError("resent")):
                    self.assertEqual(drive_local_pending(source, invocation, path, reopened),
                                     pending.after)
                self.assertEqual(reopened.connection.execute(
                    "SELECT count(*) FROM deliveries").fetchone()[0], 2)
            finally:
                reopened.close()

    def test_offline_driver_refuses_mismatched_lookup_receipt(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            pending = prepare_tick(source, start_timeline(source), invocation, path,
                                   receive=lambda *_: (), infer=lambda frame: (
                                       Record(frame.tick, "action", "step"),))
            sink = LocalDeliverySink(Path(tmp) / "sink.sqlite")
            try:
                wrong = DeliveryReceipt(pending.deliveries[0].key, "0" * 64)
                with patch.object(sink, "receipt", return_value=wrong), \
                     patch.object(sink, "put", side_effect=AssertionError("put")):
                    with self.assertRaisesRegex(TimelineError, "does not bind"):
                        drive_local_pending(source, invocation, path, sink)
                self.assertFalse(path.with_name("pending.json.settled").exists())
            finally:
                sink.close()

    def test_durable_local_sink_recovers_uncertain_ack_and_refuses_conflict(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            sink_path = Path(tmp) / "sink.sqlite"
            pending = prepare_tick(source, start_timeline(source), invocation, path,
                                   receive=lambda *_: (), infer=lambda frame: (
                                       Record(frame.tick, "action", "step"),
                                       Record(frame.tick, "smoke", "blue")))
            sink = LocalDeliverySink(sink_path)
            try:
                def lost_ack(delivery):
                    sink.put(delivery)  # Commit succeeded; caller loses the reply.
                    raise OSError("acknowledgement lost")

                with self.assertRaisesRegex(OSError, "acknowledgement lost"):
                    retry_pending(source, invocation, path, send=lost_ack)
            finally:
                sink.close()

            reopened = LocalDeliverySink(sink_path)
            try:
                first, second = pending.deliveries
                first_receipt = reopened.receipt(first)
                self.assertEqual(first_receipt,
                                 DeliveryReceipt(first.key, delivery_payload_sha256(first)))
                self.assertIsNone(reopened.receipt(second))
                changed = Delivery(first.key, first.channel,
                                   Record(first.record.tick, first.record.stream, "different"))
                with self.assertRaisesRegex(TimelineError, "conflicts"):
                    reopened.put(changed)
                self.assertEqual(reopened.receipt(first), first_receipt)
                second_receipt = reopened.put(second)
                self.assertEqual(settle_pending(source, invocation, path,
                                                (first_receipt, second_receipt)),
                                 pending.after)
                self.assertEqual(retry_pending(source, invocation, path,
                                               send=lambda *_: self.fail("sent settled")),
                                 pending.after)
                self.assertEqual(reopened.connection.execute(
                    "SELECT count(*) FROM deliveries").fetchone()[0], 2)
            finally:
                reopened.close()

    def test_retry_return_cannot_advance_until_previous_tick_settles(self):
        source, first = fixture()
        second = Invocation(first.run_id, source.id, 1, first.listen, first.sing)
        with tempfile.TemporaryDirectory() as tmp:
            first_path = Path(tmp) / "tick-0.json"
            next_path = Path(tmp) / "tick-1.json"
            pending = prepare_tick(source, start_timeline(source), first, first_path,
                                   receive=lambda *_: (),
                                   infer=lambda frame: (Record(frame.tick, "action", "step"),))
            after_retry = retry_pending(source, first, first_path, send=lambda *_: None)
            with self.assertRaisesRegex(TimelineError, "previous tick is not settled"):
                prepare_tick(source, after_retry, second, next_path,
                             receive=lambda *_: self.fail("received before settlement"),
                             infer=lambda *_: self.fail("inferred before settlement"))
            receipts = tuple(DeliveryReceipt(d.key, delivery_payload_sha256(d))
                             for d in pending.deliveries)
            settled = settle_pending(source, first, first_path, receipts)
            self.assertEqual(settled, after_retry)
            prepare_tick(source, settled, second, next_path,
                         receive=lambda *_: (), infer=lambda frame: ())

    def test_uncertain_ack_keeps_election_until_all_payload_receipts_settle(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            pending = prepare_tick(source, start_timeline(source), invocation, path,
                                   receive=lambda *_: (), infer=lambda frame: (
                                       Record(frame.tick, "action", "step"),
                                       Record(frame.tick, "smoke", "blue")))
            receipts = tuple(DeliveryReceipt(d.key, delivery_payload_sha256(d))
                             for d in pending.deliveries)
            saved = path.read_bytes()
            with self.assertRaises(TimelineError):
                settle_pending(source, invocation, path, receipts[:1])
            self.assertFalse((Path(tmp) / "pending.json.settled").exists())
            # A lost acknowledgement must replay the original election.
            replay = []
            retry_pending(source, invocation, path, send=replay.append)
            self.assertEqual(replay, list(pending.deliveries))
            wrong = (receipts[0], DeliveryReceipt(receipts[1].key, "0" * 64))
            with self.assertRaises(TimelineError):
                settle_pending(source, invocation, path, wrong)
            self.assertEqual(settle_pending(source, invocation, path, receipts), pending.after)
            self.assertEqual(settle_pending(source, invocation, path, receipts), pending.after)
            self.assertEqual(path.read_bytes(), saved)
            self.assertTrue((Path(tmp) / "pending.json.settled").exists())
            # Reopen after settlement never sends or infers again.
            self.assertEqual(retry_pending(source, invocation, path,
                                           send=lambda *_: self.fail("resent settled tick")),
                             pending.after)
            with self.assertRaises(TimelineError):
                prepare_tick(source, start_timeline(source), invocation, path,
                             receive=lambda *_: self.fail("received twice"),
                             infer=lambda *_: self.fail("inferred twice"))
            path.unlink()
            with self.assertRaises(TimelineError):
                prepare_tick(source, start_timeline(source), invocation, path,
                             receive=lambda *_: self.fail("received after lost pending"),
                             infer=lambda *_: self.fail("inferred after lost pending"))

    def test_lost_unsettled_pending_refuses_re_election(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            prepare_tick(source, start_timeline(source), invocation, path,
                         receive=lambda *_: (),
                         infer=lambda frame: (Record(frame.tick, "action", "step"),))
            path.unlink()  # An uncertain send could already be at the sink.
            with self.assertRaisesRegex(TimelineError, "already exists"):
                prepare_tick(source, start_timeline(source), invocation, path,
                             receive=lambda *_: self.fail("received again"),
                             infer=lambda *_: self.fail("inferred again"))
            with self.assertRaisesRegex(TimelineError, "already exists"):
                prepare_tick(source, start_timeline(source), invocation,
                             Path(tmp) / "different-path.json",
                             receive=lambda *_: self.fail("received via alternate path"),
                             infer=lambda *_: self.fail("inferred via alternate path"))

    def test_tampered_settlement_refuses_reopen_without_sending(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            pending = prepare_tick(source, start_timeline(source), invocation, path,
                                   receive=lambda *_: (),
                                   infer=lambda frame: (Record(frame.tick, "action", "step"),))
            receipts = tuple(DeliveryReceipt(d.key, delivery_payload_sha256(d))
                             for d in pending.deliveries)
            settle_pending(source, invocation, path, receipts)
            settled = Path(tmp) / "pending.json.settled"
            body = json.loads(settled.read_bytes())
            body["receipts"][0]["payload_sha256"] = "0" * 64
            settled.write_text(json.dumps(body))
            with self.assertRaises(TimelineError):
                retry_pending(source, invocation, path,
                              send=lambda *_: self.fail("sent past corrupt settlement"))

    def test_unreopenable_take_is_refused_before_save(self):
        source, invocation = fixture()
        empty = advance_timeline(
            source, start_timeline(source), listen=(),
            infer=lambda frame: (Record(frame.tick, "action", ""),),
        )
        # The canonical take is one byte over its 1 MiB read limit. The
        # pending envelope must not admit it by dropping the terminal LF.
        text = "b" * (1024 * 1024 - len(dump_timeline_take(empty)) + 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            with self.assertRaises(TimelineError):
                prepare_tick(source, start_timeline(source), invocation, path,
                             receive=lambda *_: (),
                             infer=lambda frame: (Record(frame.tick, "action", text),))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_output_restamped_to_earlier_tick_refuses_before_send(self):
        source, first = fixture()
        invocation = Invocation(first.run_id, source.id, 1, first.listen, first.sing)
        with tempfile.TemporaryDirectory() as tmp:
            first_path = Path(tmp) / "first.json"
            elected = prepare_tick(source, start_timeline(source), first, first_path,
                                   receive=lambda *_: (), infer=lambda frame: ())
            before = settle_pending(source, first, first_path, ())
            self.assertEqual(before, elected.after)
            path = Path(tmp) / "pending.json"
            prepare_tick(source, before, invocation, path,
                         receive=lambda *_: (),
                         infer=lambda frame: (Record(frame.tick, "action", "t1"),))
            envelope = json.loads(path.read_bytes())
            body = envelope["body"]
            body["after"]["sung"][-1]["tick"] = 0
            body["deliveries"][0]["record"]["tick"] = 0
            canonical = json.dumps(body, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":")).encode()
            envelope["sha256"] = hashlib.sha256(canonical).hexdigest()
            path.write_text(json.dumps(envelope))
            with self.assertRaises(TimelineError):
                retry_pending(source, invocation, path,
                              send=lambda *_: self.fail("sent re-stamped output"))

    def test_file_and_directory_fsync_precede_return(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            order = []
            real_fsync, real_link = os.fsync, os.link

            def observed_fsync(fd):
                order.append("fsync-dir" if stat.S_ISDIR(os.fstat(fd).st_mode)
                             else "fsync-file")
                return real_fsync(fd)

            def observed_link(src, dst):
                order.append("link")
                return real_link(src, dst)

            with patch("pending_tick.os.fsync", side_effect=observed_fsync), \
                 patch("pending_tick.os.link", side_effect=observed_link):
                prepare_tick(source, start_timeline(source), invocation, path,
                             receive=lambda *_: (),
                             infer=lambda frame: (Record(frame.tick, "action", "step"),))
            self.assertEqual(order, ["fsync-file", "link", "fsync-dir"] * 2)

    def test_racing_record_is_never_replaced(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"

            def competing_infer(frame):
                path.write_bytes(b"another election")
                return (Record(frame.tick, "action", "step"),)

            with self.assertRaises(OSError):
                prepare_tick(source, start_timeline(source), invocation, path,
                             receive=lambda *_: (), infer=competing_infer)
            self.assertEqual(path.read_bytes(), b"another election")
            self.assertEqual(len(list(Path(tmp).glob(".elected-*"))), 1)
            self.assertTrue(path.exists())

    def test_non_ascii_take_reopens_with_canonical_byte_size(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            text = "漢" * 180_000
            pending = prepare_tick(source, start_timeline(source), invocation, path,
                                   receive=lambda *_: (),
                                   infer=lambda frame: (Record(frame.tick, "action", text),))
            self.assertEqual(load_pending(source, invocation, path), pending)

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

    def test_each_saved_record_guard_refuses_before_send(self):
        source, invocation = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.json"
            prepare_tick(source, start_timeline(source), invocation, path,
                         receive=lambda *_: (Record(0, "vote", "open"),),
                         infer=lambda frame: (Record(frame.tick, "action", "step"),))
            original = json.loads(path.read_bytes())

            def write_changed(change, *, digest=True):
                envelope = json.loads(json.dumps(original))
                change(envelope["body"])
                if digest:
                    canonical = json.dumps(envelope["body"], ensure_ascii=False,
                                           sort_keys=True, separators=(",", ":")).encode()
                    envelope["sha256"] = hashlib.sha256(canonical).hexdigest()
                path.write_text(json.dumps(envelope))

            changes = {
                "stale digest": (lambda b: (
                    b["after"]["sung"][0].update(text="TAMPERED"),
                    b["deliveries"][0]["record"].update(text="TAMPERED")), False),
                "listen binding": (lambda b: b["listen"][0].update(
                    channel="input:other"), True),
                "take consistency": (lambda b: b["after"].update(next_tick=2), True),
                "input crossed": (lambda b: b["after"]["listened"][0].update(
                    stream="unbound"), True),
            }
            for name, (change, digest) in changes.items():
                with self.subTest(name=name):
                    write_changed(change, digest=digest)
                    with self.assertRaises(TimelineError):
                        retry_pending(source, invocation, path,
                                      send=lambda *_: self.fail("sent invalid record"))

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
