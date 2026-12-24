"""Write run-correlated event and transport evidence."""

import csv
import json
import time
from datetime import datetime, timezone

FIELDS = ("at_ms", "utc", "simulated", "kind", "device", "batch_id", "cmd_id",
          "job_id", "part_id", "stage", "queue_depth", "data_json")


class Evidence:
    def __init__(self, path, simulated):
        self.path = path
        self.simulated = simulated
        self.started = time.monotonic()
        path.mkdir(parents=True, exist_ok=False)
        self.events = (path / "events.csv").open("w", newline="", encoding="utf-8")
        self.serial = (path / "serial.jsonl").open("w", encoding="utf-8")
        self.tcp = (path / "tcp.jsonl").open("w", encoding="utf-8")
        self.writer = csv.DictWriter(self.events, FIELDS)
        self.writer.writeheader()

    def rows(self):
        """Every event of this run so far, as recorded, for the read-only replay routes."""
        self.events.flush()
        with (self.path / "events.csv").open(newline="", encoding="utf-8") as file:
            return [{"event_seq": number, "at_ms": int(row["at_ms"]), "kind": row["kind"],
                     "stage": row["stage"] or None, "data": json.loads(row["data_json"]),
                     **{key: row[key] or None for key in ("device", "batch_id", "cmd_id", "job_id")},
                     "part_id": int(row["part_id"]) if row["part_id"] else None}
                    for number, row in enumerate(csv.DictReader(file), 1)]

    def batches(self):
        """Finished batches of this run, newest last."""
        found = {}
        for event in self.rows():
            batch = event["batch_id"]
            if not batch:
                continue
            record = found.setdefault(batch, {"batch_id": batch, "started_ms": event["at_ms"], "outcome": None,
                                              "accepted": 0, "rejected": 0, "settings": {}})
            if event["kind"] == "batch_outcome":
                record.update(outcome=event["data"]["outcome"], ended_ms=event["at_ms"])
            elif event["kind"] == "verdict":
                record["accepted" if event["data"]["verdict"] == "PASS" else "rejected"] += 1
            elif event["kind"] == "station_stage" and event["stage"] == "completed" and not event["job_id"]:
                result = event["data"].get("result") or {}
                record["settings"].update({k: v for k, v in result.items()
                                           if k in ("target", "production_ms", "inspection_ms", "k", "n")})
        return [record for record in found.values() if record["outcome"]]

    def batch(self, batch_id):
        """One batch's events, plus what happened to the stations while it ran."""
        rows = self.rows()
        mine = [i for i, event in enumerate(rows) if event["batch_id"] == batch_id]
        if not mine:
            return None
        window = rows[mine[0]:mine[-1] + 1]
        return [event for event in window if event["batch_id"] in (batch_id, None)]

    def clock(self):
        return round((time.monotonic() - self.started) * 1000)

    def now(self):
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def event(self, event, depth):
        self.writer.writerow({
            **{key: event.get(key) for key in FIELDS if key in event},
            "utc": self.now(), "simulated": str(self.simulated).lower(),
            "queue_depth": depth, "data_json": json.dumps(event["data"], separators=(",", ":")),
        })
        self.events.flush()

    def trace(self, device, direction, raw, message, seq, error):
        line = {"at_ms": self.clock(), "utc": self.now(), "simulated": self.simulated,
                "direction": direction, "seq": seq, "message": message,
                "raw_hex": raw.hex(), "error": error}
        file = self.serial if device == "A" else self.tcp
        file.write(json.dumps(line, separators=(",", ":")) + "\n")
        file.flush()

    def close(self):
        for file in (self.events, self.serial, self.tcp):
            file.close()
