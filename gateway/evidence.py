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
