"""Offline durable sink specimen for pending-tick failure tests; no transport."""

import hashlib
from pathlib import Path
import sqlite3

from pending_tick import DeliveryReceipt, delivery_payload_bytes
from timeline import TimelineError
from workload import Delivery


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
