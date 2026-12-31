"""Local pending-tick custody. No transport, scheduler, or model is opened here."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Callable

from timeline import (TAKE_BYTES, TAKE_RECORDS, Record, Timeline, TimelineError, TimelineTake,
                      advance_timeline, dump_timeline_take, load_timeline_take)
from workload import Binding, Delivery, Invocation, _validate


@dataclass(frozen=True)
class PendingTick:
    source_id: str
    source_sha256: str
    run_id: str
    tick: int
    listen: tuple[Binding, ...]
    sing: tuple[Binding, ...]
    before: TimelineTake
    after: TimelineTake
    deliveries: tuple[Delivery, ...]


@dataclass(frozen=True)
class DeliveryReceipt:
    """A trusted sink's durable acknowledgement of exact delivered bytes."""
    key: str
    payload_sha256: str


def delivery_payload_bytes(delivery: Delivery) -> bytes:
    payload = {"channel": delivery.channel, "record": _record(delivery.record)}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def delivery_payload_sha256(delivery: Delivery) -> str:
    return hashlib.sha256(delivery_payload_bytes(delivery)).hexdigest()


def _key(source: Timeline, run_id: str, tick: int, index: int) -> str:
    # Length-delimited canonical JSON avoids delimiter collisions in run IDs.
    identity = json.dumps(["thornfield.delivery.v1", source.id, run_id, tick, index],
                          ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "thornfield.delivery.v1:sha256:" + hashlib.sha256(identity).hexdigest()


def _binding(value: Binding) -> dict:
    return {"stream": value.stream, "channel": value.channel}


def _record(value: Record) -> dict:
    return {"tick": value.tick, "stream": value.stream, "text": value.text}


def _canonical_take_bytes(value: dict) -> bytes:
    # Match timeline.dump_timeline_take exactly, including its terminal LF.
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _encode(pending: PendingTick) -> bytes:
    body = {
        "version": 1, "source_id": pending.source_id,
        "source_sha256": pending.source_sha256,
        "run_id": pending.run_id, "tick": pending.tick,
        "listen": [_binding(b) for b in pending.listen],
        "sing": [_binding(b) for b in pending.sing],
        "before": json.loads(dump_timeline_take(pending.before)),
        "after": json.loads(dump_timeline_take(pending.after)),
        "deliveries": [{"key": d.key, "channel": d.channel,
                        "record": _record(d.record)} for d in pending.deliveries],
    }
    body_bytes = json.dumps(body, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":")).encode("utf-8")
    envelope = {"body": body, "sha256": hashlib.sha256(body_bytes).hexdigest()}
    return (json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _strict_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise TimelineError("duplicate pending-tick key")
        result[key] = value
    return result


def _decode(source: Timeline, invocation: Invocation, raw: bytes) -> PendingTick:
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= 4 * 1024 * 1024:
        raise TimelineError("invalid pending-tick bytes")
    try:
        envelope = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_pairs)
        if not isinstance(envelope, dict) or set(envelope) != {"body", "sha256"}:
            raise TimelineError("invalid pending-tick envelope")
        body = envelope["body"]
        if not isinstance(body, dict) or set(body) != {
            "version", "source_id", "source_sha256", "run_id", "tick", "listen",
            "sing", "before", "after", "deliveries"
        }:
            raise TimelineError("invalid pending-tick body")
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")).encode("utf-8")
        if envelope["sha256"] != hashlib.sha256(canonical).hexdigest():
            raise TimelineError("pending-tick digest mismatch")
        if (type(body["version"]) is not int or body["version"] != 1
            or body["source_id"] != source.id or body["source_sha256"] != source.sha256
            or body["run_id"] != invocation.run_id or type(body["tick"]) is not int
            or body["tick"] != invocation.tick):
            raise TimelineError("pending-tick identity mismatch")
        if (body["listen"] != [_binding(b) for b in invocation.listen]
            or body["sing"] != [_binding(b) for b in invocation.sing]):
            raise TimelineError("pending-tick binding mismatch")
        before = load_timeline_take(source, _canonical_take_bytes(body["before"]))
        after = load_timeline_take(source, _canonical_take_bytes(body["after"]))
        _validate(source, before, invocation)
        if (after.next_tick != before.next_tick + 1
            or after.listened[:len(before.listened)] != before.listened
            or after.sung[:len(before.sung)] != before.sung):
            raise TimelineError("pending-tick take mismatch")
        new_listen = after.listened[len(before.listened):]
        if any(r.tick != invocation.tick or r.stream not in {b.stream for b in invocation.listen}
               for r in new_listen):
            raise TimelineError("pending-tick input crossed binding")
        outputs = after.sung[len(before.sung):]
        if any(r.tick != invocation.tick for r in outputs):
            raise TimelineError("pending-tick output crossed tick")
        channels = {b.stream: b.channel for b in invocation.sing}
        expected = [{"key": _key(source, invocation.run_id, invocation.tick, i),
                     "channel": channels[r.stream], "record": _record(r)}
                    for i, r in enumerate(outputs)]
        if body["deliveries"] != expected:
            raise TimelineError("pending-tick delivery mismatch")
        deliveries = tuple(Delivery(item["key"], item["channel"], Record(**item["record"]))
                           for item in expected)
        return PendingTick(source.id, source.sha256, invocation.run_id, invocation.tick,
                           invocation.listen, invocation.sing, before, after, deliveries)
    except (UnicodeError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise TimelineError("invalid pending tick") from exc


def load_pending(source: Timeline, invocation: Invocation, path: Path) -> PendingTick:
    """Reopen exact saved outputs; refuse stale identity or changed authorization."""
    path = Path(path)
    raw = path.read_bytes()
    pending = _decode(source, invocation, raw)
    _validate_election(path, pending, raw)
    return pending


def _settled_path(path: Path) -> Path:
    return path.with_name(path.name + ".settled")


def _elected_path(path: Path, source_sha256: str, run_id: str, tick: int) -> Path:
    identity = json.dumps([source_sha256, run_id, tick], ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
    return path.parent / (".elected-" + hashlib.sha256(identity).hexdigest())


def _election_record(path: Path, pending: PendingTick, raw: bytes) -> bytes:
    body = {"version": 1, "source_id": pending.source_id,
            "source_sha256": pending.source_sha256, "run_id": pending.run_id,
            "tick": pending.tick, "pending_name": path.name,
            "pending_sha256": hashlib.sha256(raw).hexdigest()}
    return (json.dumps(body, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _validate_election(path: Path, pending: PendingTick, raw: bytes) -> None:
    try:
        elected_raw = _elected_path(path, pending.source_sha256,
                                    pending.run_id, pending.tick).read_bytes()
    except OSError as exc:
        raise TimelineError("election custody is missing") from exc
    if elected_raw != _election_record(path, pending, raw):
        raise TimelineError("election does not match pending custody")


def _require_previous_settled(source: Timeline, take: TimelineTake,
                              invocation: Invocation, path: Path) -> None:
    if invocation.tick == 0:
        return
    marker = _elected_path(path, source.sha256, invocation.run_id,
                           invocation.tick - 1)
    try:
        body = json.loads(marker.read_bytes(), object_pairs_hook=_strict_pairs)
        name = body["pending_name"]
        if (not isinstance(name, str) or not name or Path(name).name != name
            or name in (".", "..")):
            raise TimelineError("invalid previous election path")
        previous_path = path.parent / name
        raw = previous_path.read_bytes()
        envelope = json.loads(raw, object_pairs_hook=_strict_pairs)
        saved = envelope["body"]
        previous_invocation = Invocation(
            invocation.run_id, source.id, invocation.tick - 1,
            tuple(Binding(**item) for item in saved["listen"]),
            tuple(Binding(**item) for item in saved["sing"]))
        previous = _decode(source, previous_invocation, raw)
        _validate_election(previous_path, previous, raw)
        _validate_settled(previous_path, previous, raw)
        if previous.after != take:
            raise TimelineError("take differs from previous settled tick")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise TimelineError("previous tick is not settled") from exc


def _settled_body(pending: PendingTick, raw: bytes) -> dict:
    return {
        "version": 1, "source_id": pending.source_id, "run_id": pending.run_id,
        "tick": pending.tick, "pending_sha256": hashlib.sha256(raw).hexdigest(),
        "receipts": [{"key": d.key, "payload_sha256": delivery_payload_sha256(d)}
                     for d in pending.deliveries],
    }


def _validate_settled(path: Path, pending: PendingTick, raw: bytes) -> None:
    settled_raw = _settled_path(path).read_bytes()
    if not 1 <= len(settled_raw) <= 4 * 1024 * 1024:
        raise TimelineError("invalid settled tick bytes")
    try:
        saved = json.loads(settled_raw, object_pairs_hook=_strict_pairs)
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise TimelineError("invalid settled tick") from exc
    if (not isinstance(saved, dict) or type(saved.get("version")) is not int
        or saved != _settled_body(pending, raw)):
        raise TimelineError("settled tick does not match pending custody")


def _sync_directory(path: Path) -> None:
    directory = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _atomic_create(path: Path, raw: bytes) -> None:
    """Publish once; never replace a conflicting or already-sent pending record."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.link(name, path)  # EEXIST refuses a second election.
        _sync_directory(path.parent)
    finally:
        os.unlink(name)


def _elect(path: Path, pending: PendingTick, raw: bytes) -> None:
    """Make the saved text at `path` the only one this tick can ever have here.

    The first marker wins. Finding the same one is fine: another process may
    have recovered this very file. Any other means a different text was elected.
    """
    elected = _elected_path(path, pending.source_sha256, pending.run_id, pending.tick)
    record = _election_record(path, pending, raw)
    try:
        _atomic_create(elected, record)
    except FileExistsError as exc:
        if elected.read_bytes() != record:
            raise TimelineError("another text is already elected for this tick") from exc
        _sync_directory(path.parent)


def _require_room(take: TimelineTake, invocation: Invocation, reserve: int) -> None:
    if type(reserve) is not int or not 1 <= reserve <= TAKE_BYTES:
        raise TimelineError("invalid reserve")
    if (len(dump_timeline_take(take)) + reserve > TAKE_BYTES
        or len(take.listened) + len(invocation.listen) > TAKE_RECORDS
        or len(take.sung) + len(invocation.sing) > TAKE_RECORDS):
        raise TimelineError("no room left in the take for another tick")


def prepare_tick(
    source: Timeline, take: TimelineTake, invocation: Invocation, path: Path, *,
    receive: Callable[[Binding, int], tuple[Record, ...]], infer: Callable,
    reserve: int = 64 * 1024,
) -> PendingTick:
    """Elect exactly once and durably save before any caller may send.

    `reserve` is how many bytes this tick's records may add to the saved take.
    Without that much room nothing is received and no model is asked. A tick
    that stays within it always fits; one that goes over is saved only if it
    still fits. This does not make a long story fit.
    """
    _validate(source, take, invocation)
    _require_previous_settled(source, take, invocation, Path(path))
    elected = _elected_path(Path(path), source.sha256, invocation.run_id,
                            invocation.tick)
    if (Path(path).exists() or elected.exists()
        or _settled_path(Path(path)).exists()):
        raise TimelineError("pending tick already exists; recover it instead")
    _require_room(take, invocation, reserve)
    inputs = []
    for binding in invocation.listen:
        received = receive(binding, invocation.tick)
        if not isinstance(received, tuple) or any(
            not isinstance(r, Record) or r.stream != binding.stream for r in received
        ):
            raise TimelineError("receiver crossed a stream binding")
        inputs.extend(received)
    after = advance_timeline(source, take, listen=tuple(inputs), infer=infer)
    channels = {b.stream: b.channel for b in invocation.sing}
    outputs = after.sung[len(take.sung):]
    deliveries = tuple(Delivery(_key(source, invocation.run_id, invocation.tick, i),
                                channels[r.stream], r) for i, r in enumerate(outputs))
    pending = PendingTick(source.id, source.sha256, invocation.run_id, invocation.tick,
                          invocation.listen, invocation.sing, take, after, deliveries)
    raw = _encode(pending)
    _decode(source, invocation, raw)
    # The text first, then the marker that elects it. Nothing can be sent without
    # the marker, so after a crash between the two, recover_pending may still
    # elect the saved text. A marker without its text stays a refusal.
    _atomic_create(Path(path), raw)
    _elect(Path(path), pending, raw)
    return pending


def recover_pending(source: Timeline, take: TimelineTake, invocation: Invocation,
                    path: Path) -> PendingTick:
    """After a restart: go on with the text saved at `path`, whatever step the
    crash hit. Never receives, infers or sends. Safe to call again.

    Refuses when another text was elected for this tick, when the saved one does
    not follow from `take`, and when a settled tick has lost its marker.
    """
    path = Path(path)
    raw = path.read_bytes()
    pending = _decode(source, invocation, raw)
    if pending.before != take:
        raise TimelineError("saved tick does not follow this take")
    _require_previous_settled(source, take, invocation, path)
    elected = _elected_path(path, source.sha256, invocation.run_id, invocation.tick)
    if _settled_path(path).exists() and not elected.exists():
        raise TimelineError("election custody is missing")
    _sync_directory(path.parent)  # The crash may have come before this.
    _elect(path, pending, raw)
    return pending


def retry_pending(source: Timeline, invocation: Invocation, path: Path, *,
                  send: Callable[[Delivery], None]) -> TimelineTake:
    """Retry saved deliveries only. The sink MUST deduplicate stable keys."""
    path = Path(path)
    raw = path.read_bytes()
    pending = _decode(source, invocation, raw)
    _validate_election(path, pending, raw)
    if _settled_path(path).exists():
        _validate_settled(path, pending, raw)
        return pending.after
    for delivery in pending.deliveries:
        send(delivery)
    return pending.after


def settle_pending(source: Timeline, invocation: Invocation, path: Path,
                   receipts: tuple[DeliveryReceipt, ...]) -> TimelineTake:
    """Record complete sink custody; keep the pending election permanently.

    Only a trusted adapter may supply durable sink receipts. A callback return
    or an uncertain HTTP acknowledgement is not a receipt. No archive/delete
    operation is exposed: both records remain the local election ledger.
    """
    path = Path(path)
    raw = path.read_bytes()
    pending = _decode(source, invocation, raw)
    _validate_election(path, pending, raw)
    expected = tuple(DeliveryReceipt(d.key, delivery_payload_sha256(d))
                     for d in pending.deliveries)
    if (not isinstance(receipts, tuple)
        or any(type(receipt) is not DeliveryReceipt for receipt in receipts)
        or receipts != expected):
        raise TimelineError("incomplete or conflicting delivery receipts")
    settled = _settled_path(path)
    if settled.exists():
        _validate_settled(path, pending, raw)
        return pending.after
    body = _settled_body(pending, raw)
    record = (json.dumps(body, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")) + "\n").encode("utf-8")
    _atomic_create(settled, record)
    return pending.after
