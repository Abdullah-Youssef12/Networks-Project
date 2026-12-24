"""Fixed-size ATR runs. All test deadlines and intervals use one monotonic clock."""
import asyncio
import csv
from itertools import product
import json
import math
from pathlib import Path
import statistics
import struct
import time
import uuid

from .links import link
from .protocol import crc

PROTOCOLS = ("serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus")
SIZES = (16, 64, 128)
RATES = (10, 50)
FAULTS = {40: "omit", 80: "duplicate", 120: "corrupt", 160: "delay", 240: "disconnect"}
COUNT = 500


def atr(test, seq, size):
    body = struct.pack(">HIH", test, seq, size) + bytes((seq+i) % 256 for i in range(size))
    return body + struct.pack(">H", crc(body))


def matrix():
    return list(product(("normal", "fault"), PROTOCOLS, SIZES, RATES, range(1, 4)))


def save_rows(path, rows):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


class Trial:
    def __init__(self, case, test, simulated):
        kind, protocol, size, rate, repetition = case
        self.config = dict(test_id=test, protocol=protocol, size=size, rate=rate,
                           repetition=repetition, kind=kind, simulated=simulated)
        self.test, self.size, self.rate = test, size, rate
        self.faults = FAULTS if kind == "fault" else {}
        self.rows = []
        self.samples = []
        self.highest = -1
        self.recovery = self.interrupted = None
        self.stale = 0
        self.delayed = False

    def receive(self, record):
        now = time.perf_counter()
        if len(record) < 8:
            self.stale += 1
            return
        test, seq, size = struct.unpack(">HIH", record[:8])
        if test != self.test or seq >= len(self.rows):
            self.stale += 1
            return
        row = self.rows[seq]
        if row["fault"] == "delay" and not self.delayed:
            self.delayed = True
            asyncio.get_running_loop().call_later(1.15, self.receive, record)
            return
        row["rx_hex"] = record.hex()
        if size != self.size or record != atr(test, seq, self.size):
            row["corrupt"] += 1
            return
        if row["rtt_ms"] != "":
            row["duplicates"] += 1
            return
        elapsed = now - row["sent_s"]
        row["rtt_ms"] = elapsed * 1000
        row["late"] = int(elapsed > 1)
        row["out_of_order"] = int(seq < self.highest)
        self.highest = max(seq, self.highest)
        if elapsed <= 1:
            self.samples.append(elapsed * 1000)
            if self.interrupted and row["sent_s"] > self.interrupted and self.recovery is None:
                self.recovery = now - self.interrupted

    async def transmit(self, send, record, row):
        try:
            result = await send(record)
            if isinstance(result, bytes):
                row["wire_hex"] = result.hex()
            elif self.config["protocol"].startswith("mqtt") and result is not None:
                row["mqtt_mid"] = result.mid
                if self.config["protocol"] == "mqtt1":
                    await asyncio.to_thread(result.wait_for_publish, 1)
                    if result.is_published():
                        row["puback_ms"] = 1000 * (time.perf_counter()-row["sent_s"])
        except (OSError, ValueError, RuntimeError, EOFError) as exc:
            row["error"] = str(exc) or type(exc).__name__

    async def run(self, controller, update, count=COUNT):
        protocol = self.config["protocol"]
        simulated = self.config["simulated"]
        split = next((seq for seq, fault in self.faults.items() if fault == "disconnect"), count)
        segments = [(0, split), (split, count)] if 0 < split < count else [(0, count)]
        for first, end in segments:
            if first:
                self.interrupted = time.perf_counter()
                if simulated:
                    await asyncio.sleep(.1)
                elif protocol in ("serial", "tcp"):
                    peer = controller.peers["A" if protocol == "serial" else "B"]
                    original = peer.channel
                    await original.close()
                    async with asyncio.timeout(16):
                        while peer.channel is original or not peer.ready:
                            await asyncio.sleep(.05)
                elif protocol.startswith("mqtt"):
                    broker = controller.broker.client
                    broker.disconnect()
                    await asyncio.to_thread(broker.loop_stop)
                    await asyncio.to_thread(broker.reconnect)
                    broker.loop_start()
                    async with asyncio.timeout(10):
                        while not broker.is_connected():
                            await asyncio.sleep(.02)
                else:
                    # The previous socket has closed. Reopen after a controlled outage.
                    await asyncio.sleep(.25)
            async with link(controller, protocol, self.receive, simulated) as send:
                start = time.perf_counter()
                tasks = []
                try:
                    for seq in range(first, end):
                        await asyncio.sleep(max(0, start + (seq-first)/self.rate - time.perf_counter()))
                        fault = self.faults.get(seq, "")
                        data = atr(self.test, seq, self.size)
                        if fault == "corrupt":
                            data = data[:8] + bytes([data[8]^1]) + data[9:]
                        row = dict(test_id=self.test, seq=seq, fault=fault, sent_s=time.perf_counter(),
                                   tx_hex=data.hex(), wire_hex="", rx_hex="", rtt_ms="", late=0,
                                   corrupt=0, duplicates=0, out_of_order=0, error="", mqtt_mid="", puback_ms="")
                        self.rows.append(row)
                        if fault != "omit":
                            for _ in range(2 if fault == "duplicate" else 1):
                                tasks.append(asyncio.create_task(self.transmit(send, data, row)))
                        if seq % self.rate == 0:
                            update(self.metrics())
                    await asyncio.gather(*tasks)
                    await asyncio.sleep(1.1)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        return self.metrics()

    def metrics(self):
        values = self.samples
        n = len(self.rows)
        span = self.rows[-1]["sent_s"] - self.rows[0]["sent_s"]
        window = max(span + 1/self.rate, max((r["sent_s"] + r["rtt_ms"]/1000 -
                     self.rows[0]["sent_s"] for r in self.rows if r["rtt_ms"] != ""), default=0))
        differences = [abs(a-b) for a,b in zip(values, values[1:])]
        result = dict(self.config, sent=n, valid=len(values),
                      achieved_hz=(n-1)/span if span else 0,
                      success_pct=100*len(values)/n, goodput_Bps=len(values)*self.size/window,
                      mean_ms=statistics.mean(values) if values else None,
                      median_ms=statistics.median(values) if values else None,
                      p95_ms=sorted(values)[math.ceil(.95*len(values))-1] if values else None,
                      std_ms=statistics.pstdev(values) if values else None,
                      jitter_ms=statistics.mean(differences) if differences else None,
                      missing=sum(r["rtt_ms"] == "" and not r["corrupt"] for r in self.rows),
                      stale=self.stale, recovery_s=self.recovery,
                      errors=sum(bool(r["error"]) for r in self.rows))
        for key in ("duplicates", "late", "corrupt", "out_of_order"):
            result[key] = sum(r[key] for r in self.rows)
        return result


class Benchmark:
    def __init__(self, controller, simulated):
        self.controller = controller
        self.simulated = simulated
        self.task = self.summary = None
        self.next_test = 0
        self.status = {"state": "Idle", "simulated": simulated}

    def handle(self, body):
        c = self.controller
        if body.get("gateway_id") != c.gateway_id:
            raise ValueError("Stale gateway")
        if c.state != "Idle" or c.phase or (self.task and not self.task.done()):
            raise ValueError("Busy")
        action = body["action"]
        common = {"gateway_id", "action"}
        if action in ("production", "benchmark"):
            if set(body) != common:
                raise ValueError("Unexpected mode fields")
            c.mode = action
            c.event("mode", mode=action)
            return {"mode": action}
        if c.mode != "benchmark" or not c.links_healthy:
            raise ValueError("Select benchmarking and connect stations")
        if c.inspector.path == "relay":
            raise ValueError("Benchmarking needs the inspector on the direct link")
        if action == "single":
            common.update(("kind", "protocol", "size", "rate"))
        if set(body) - common - {"resume"}:
            raise ValueError("Unexpected benchmark fields")
        cases = matrix()
        if action == "single":
            case = (body["kind"], body["protocol"], body["size"], body["rate"], 1)
            if case not in cases or type(case[2]) != int or type(case[3]) != int:
                raise ValueError("Invalid test case")
            cases = [case]
        elif action != "matrix":
            raise ValueError("Bad action")
        name = body.get("resume") or uuid.uuid4().hex
        if not isinstance(name, str) or uuid.UUID(hex=name).hex != name:
            raise ValueError("Invalid suite ID")
        folder = Path("artifacts") / ("simulated" if self.simulated else "physical") / name
        folder.mkdir(parents=True, exist_ok=True)
        spec = json.dumps(cases)
        manifest = folder/"cases.json"
        if manifest.exists() and manifest.read_text() != spec:
            raise ValueError("Resume settings differ")
        manifest.write_text(spec)
        self.summary = folder/"summary.csv"
        self.status = dict(state="Running", suite=name, simulated=self.simulated, total=len(cases))
        self.controller.event("benchmark_started", suite=name, simulated=self.simulated)
        self.task = asyncio.create_task(self.run(folder, cases))
        return self.status

    async def run(self, folder, cases):
        results = []
        try:
            for raw in folder.glob("[0-9][0-9][0-9]*.csv"):
                with raw.open(newline="") as file:
                    first = next(csv.DictReader(file), None)
                    if first:
                        self.next_test = max(self.next_test, int(first["test_id"]))
            for index, case in enumerate(cases, 1):
                path = folder/f"{index:03}.json"
                self.status["run"] = index
                if not path.exists():
                    for attempt in range(3):
                        if attempt:
                            await asyncio.sleep(12)
                        async with asyncio.timeout(45):
                            while not self.controller.links_healthy:
                                await asyncio.sleep(.25)
                        self.next_test = max(self.next_test % 31000 + 1, index)
                        trial = Trial(case, self.next_test, self.simulated)

                        def update(metrics):
                            self.status["metrics"] = metrics

                        try:
                            result = await trial.run(self.controller, update)
                            update(result)
                        except (OSError, TimeoutError, EOFError) as exc:
                            if trial.rows:
                                save_rows(folder/f"{index:03}-interrupted-{uuid.uuid4().hex}.csv", trial.rows)
                            self.controller.event("test_interrupted", error=str(exc), run=index)
                            if attempt == 2:
                                raise
                            continue
                        if result["valid"]:
                            save_rows(path.with_suffix(".csv"), trial.rows)
                            break
                        save_rows(folder/f"{index:03}-no-reply-{uuid.uuid4().hex}.csv", trial.rows)
                        self.controller.event("no_valid_reply", run=index)
                    else:
                        raise ValueError("No valid replies after three attempts")
                    temp = path.with_suffix(".tmp")
                    temp.write_text(json.dumps(result, indent=2))
                    temp.replace(path)
                results.append(json.loads(path.read_text()))
                self.status["metrics"] = results[-1]
                save_rows(self.summary, results)
                self.status["results"] = results[-6:]
            self.status["state"] = "Completed"
        except Exception as exc:
            self.status.update(state="Failed", error=str(exc) or type(exc).__name__)
        finally:
            self.controller.event("benchmark_finished", outcome=self.status["state"])

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
