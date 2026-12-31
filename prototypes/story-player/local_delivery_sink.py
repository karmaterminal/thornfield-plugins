"""Offline durable sink specimen for pending-tick failure tests; no transport."""

import hashlib
from pathlib import Path
import sqlite3

from pending_tick import (DeliveryReceipt, delivery_payload_bytes,
                          delivery_payload_sha256, load_pending, retry_pending,
                          settle_pending)
from timeline import Timeline, TimelineError, TimelineTake
from workload import Delivery, Invocation


class LocalDeliverySink:
    """One SQLite file per sink; same key with different bytes is a hard conflict."""

    def __init__(self, path: Path):
        self.connection = sqlite3.connect(Path(path))
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA synchronous=FULL")
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS deliveries (key TEXT PRIMARY KEY, payload BLOB NOT NULL)")
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def receipt(self, delivery: Delivery) -> DeliveryReceipt | None:
        payload = delivery_payload_bytes(delivery)
        row = self.connection.execute(
            "SELECT payload FROM deliveries WHERE key = ?", (delivery.key,)).fetchone()
        if row is None:
            return None
        if row[0] != payload:
            raise TimelineError("delivery key conflicts with stored payload")
        return DeliveryReceipt(delivery.key, hashlib.sha256(payload).hexdigest())

    def put(self, delivery: Delivery) -> DeliveryReceipt:
        payload = delivery_payload_bytes(delivery)
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute(
                "SELECT payload FROM deliveries WHERE key = ?", (delivery.key,)).fetchone()
            if row is None:
                self.connection.execute(
                    "INSERT INTO deliveries (key, payload) VALUES (?, ?)",
                    (delivery.key, payload))
            elif row[0] != payload:
                raise TimelineError("delivery key conflicts with stored payload")
        return DeliveryReceipt(delivery.key, hashlib.sha256(payload).hexdigest())


def drive_local_pending(source: Timeline, invocation: Invocation, path: Path,
                        sink: LocalDeliverySink) -> TimelineTake:
    """Offline receipt/settlement boundary; never infer, receive or use transport.

    A lost put reply leaves the election unsettled. On the next call, lookup
    recovers exact stored bytes before an identical retry is considered.
    """
    pending = load_pending(source, invocation, path)
    if Path(path).with_name(Path(path).name + ".settled").exists():
        def refuse_resend(_delivery: Delivery) -> None:
            raise TimelineError("settled tick attempted to resend")
        return retry_pending(source, invocation, path, send=refuse_resend)
    receipts = []
    for delivery in pending.deliveries:
        receipt = sink.receipt(delivery)
        if receipt is None:
            receipt = sink.put(delivery)
        expected = DeliveryReceipt(delivery.key, delivery_payload_sha256(delivery))
        if receipt != expected:
            raise TimelineError("sink receipt does not bind delivered payload")
        receipts.append(receipt)
    return settle_pending(source, invocation, path, tuple(receipts))
