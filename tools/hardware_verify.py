"""Run the COM8 smoke test or the complete two-board verification and capture."""

import argparse
import asyncio
import csv
import json
import os
from contextlib import AsyncExitStack
from statistics import median
from datetime import datetime
from pathlib import Path

from aiohttp import ClientSession

from gateway.__main__ import bench
from gateway.evidence import Evidence
from gateway.protocol import new_id
from gateway.simulator import connect_inspection
from .capture_demo import DEMO_SETTINGS, annotate, plot_queue


async def wait_for(check, seconds=10):
    async with asyncio.timeout(seconds):
        while not (value := check()):
            await asyncio.sleep(0.025)
    return value


class Verification:
    def __init__(self, controller, client, args):
        self.controller = controller
        self.client = client
        self.base = f"http://{args.host}:{args.http_port}"
        self.folder = args.run_dir
        self.checks = []
        self.page = None
        self.last_command_body = None

    def record(self, name, status, detail):
        self.checks.append({"check": name, "status": status, "detail": detail})
        (self.folder / "checks.json").write_text(json.dumps(self.checks, indent=2) + "\n", encoding="utf-8")
        print(f"{status} {name} | {detail}", flush=True)

    async def check(self, name, action):
        try:
            result, detail = await action()
        except Exception as error:
            self.record(name, "FAIL", str(error) or type(error).__name__)
            raise
        self.record(name, "PASS", detail)
        return result

    async def command(self, action, **settings):
        if self.page is not None:
            for key, value in settings.items():
                await self.page.locator(f'[name="{key}"]').fill(str(value))
            async with self.page.expect_response(
                lambda response: response.url.endswith("/api/commands") and response.request.method == "POST"
            ) as sent:
                await self.page.locator("#" + action).click()
            response = await sent.value
            assert response.status == 202, await response.text()
            self.last_command_body = response.request.post_data_json
            return self.last_command_body["cmd_id"]
        identity = new_id()
        body = {"gateway_id": self.controller.gateway_id, "cmd_id": identity, "action": action}
        if settings:
            body["settings"] = settings
        self.last_command_body = body
        async with self.client.post(self.base + "/api/commands", json=body) as response:
            if response.status != 202:
                raise RuntimeError(await response.text())
        return identity

    async def settled(self, identity):
        def terminal():
            status = self.controller.status(identity)
            return status if status["stage"] in {"completed", "failed"} else None
        status = await wait_for(terminal)
        if status["stage"] != "completed":
            raise RuntimeError(str(status))
        return status

    def state(self):
        return self.controller.snapshot()

    def current(self):
        return self.state()["batch"]

    async def ready(self):
        await wait_for(lambda: self.controller.ready, 85)
        return None, "Both peers returned hello and a fresh heartbeat"

    async def screenshot(self, state, name, notice=None):
        if self.page is None:
            return
        from playwright.async_api import expect

        await expect(self.page.locator("#state")).to_have_text(state)
        if notice:
            await expect(self.page.locator("#notice")).to_contain_text(notice)
        await self.page.screenshot(path=self.folder / f"console-{name}.png", full_page=True)

    async def nominal(self, target=10, production_ms=1000, inspection_ms=250, k=1, n=3,
                      *, label="baseline", duplicate=False):
        settings = {"target": target, "production_ms": production_ms,
                    "inspection_ms": inspection_ms, "k": k, "n": n}
        async with self.client.ws_connect(self.base + "/ws") as ws:
            initial = await ws.receive_json()
            assert initial["type"] == "snapshot" and initial["ready"], initial
            start = await self.command("start", **settings)
            running = await self.settled(start)
            if duplicate:
                saved_batch = self.current()["batch_id"]
                async with self.client.post(self.base + "/api/commands", json=self.last_command_body) as response:
                    assert response.status == 200, await response.text()
                    assert await response.json() == running
                assert self.current()["batch_id"] == saved_batch
            await self.screenshot("Running", f"{label}-running")
            async with asyncio.timeout(25):
                while True:
                    update = await ws.receive_json()
                    batch = update.get("batch")
                    if batch and batch["batch_id"] != (initial["batch"] or {}).get("batch_id") and batch["outcome"]:
                        break
        fail_parts = [part["part_id"] for part in batch["parts"] if part["verdict"] == "FAIL"]
        expected = [part for part in range(1, target + 1) if (part + k) % n == 0]
        assert batch["outcome"] == "COMPLETED", batch
        assert batch["settings"] == settings and batch["produced"] == target and fail_parts == expected, batch
        assert [p["part_id"] for p in batch["parts"]] == list(range(1, target + 1)), batch
        assert (batch["accepted"], batch["rejected"]) == (target - len(expected), len(expected)), batch
        if self.page is not None:
            from playwright.async_api import expect
            await expect(self.page.locator("#outcome")).to_have_text("COMPLETED")
            await expect(self.page.locator("#inspected")).to_have_text(f"{target} / {target}")
            await expect(self.page.locator("#accepted")).to_have_text(str(target - len(expected)))
            await expect(self.page.locator("#rejected")).to_have_text(str(len(expected)))
            await expect(self.page.locator("#depth")).to_have_text("0 / 4")
            await expect(self.page.locator("#activity")).to_contain_text(f"B · Inspect · Job {target:03d} · Part {target}")
            await self.screenshot("Idle", f"{label}-completed")
        if target == 10:
            (self.folder / f"{label}-batch.json").write_text(
                json.dumps(batch, indent=2) + "\n", encoding="utf-8")
        if duplicate:
            stages = [r["stage"] for r in self.events() if r["kind"] == "operator_stage" and r["cmd_id"] == start]
            assert stages == ["delivered", "accepted", "completed"], stages
            a_starts = [r for r in self.events() if r["kind"] == "station_stage" and r["device"] == "A"
                        and r["cmd_id"] == start and r["stage"] == "completed"]
            assert len(a_starts) == 1
            self.record("duplicate_start", "PASS", "Same exact Start body and command ID returned the recorded result; one batch and one A completion")
        return batch, f"{target} produced, {batch['accepted']} PASS, {batch['rejected']} FAIL; failed IDs {fail_parts}"

    def events(self):
        with (self.folder / "events.csv").open(encoding="utf-8", newline="") as file:
            return list(csv.DictReader(file))

    async def controls(self):
        await self.settled(await self.command("start", **{
            **DEMO_SETTINGS, "target": 20, "production_ms": 450, "inspection_ms": 800,
        }))
        await wait_for(lambda: self.state()["queue"]["active_job_id"])
        await self.settled(await self.command("pause"))
        assert self.state()["state"] == "Paused", self.state()
        await self.screenshot("Paused", "paused")
        produced = self.current()["produced"]
        await wait_for(lambda: self.state()["queue"]["active_job_id"] is None)
        await asyncio.sleep(0.55)
        assert self.current()["produced"] == produced, self.current()
        await self.settled(await self.command("resume"))
        await wait_for(lambda: self.current()["produced"] > produced)
        await self.settled(await self.command("stop"))
        assert self.current()["outcome"] == "STOPPED" and self.controller.ready, self.state()
        await self.screenshot("Idle", "stopped")
        return None, "In-flight work settled during Pause; Resume produced more; Stop sealed the batch"

    async def retry(self):
        board = self.controller.peers["B"]
        receive_reply = board.receive_reply
        first = None
        replay_at = None
        clock = asyncio.get_running_loop().time

        def drop_once(reply):
            nonlocal first, replay_at
            if reply["type"] == "done" and reply["for_type"] == "inspect":
                if first is None:
                    first = reply
                    self.controller.event("verification_drop_once", reply, reason="first physical completion ignored")
                    return
                assert reply == first
                replay_at = clock()
            receive_reply(reply)

        board.receive_reply = drop_once
        try:
            await self.settled(await self.command("start", **{
                **DEMO_SETTINGS, "target": 1, "production_ms": 250, "inspection_ms": 850,
            }))
            await wait_for(lambda: self.current()["outcome"] is not None, 7)
        finally:
            board.receive_reply = receive_reply

        assert first and replay_at is not None, "No cached completion recovered"
        assert (self.current()["accepted"], self.current()["rejected"]) == (1, 0), self.current()
        with (self.folder / "events.csv").open(encoding="utf-8", newline="") as file:
            attempts = [row for row in csv.DictReader(file) if row["kind"] == "request_sent"
                        and row["job_id"] == first["job_id"]]
        assert len(attempts) == 2, attempts
        latest_send = self.controller.evidence.started + int(attempts[-1]["at_ms"]) / 1000
        assert replay_at - latest_send < 0.82, "Completion did not demonstrate a cached response"
        return first, "Two identical inspect sends, one counted verdict, cached completion before fresh timer duration"

    async def stale_and_disconnect(self, old):
        await self.settled(await self.command("start", **{
            **DEMO_SETTINGS, "target": 10, "production_ms": 1100, "inspection_ms": 1100,
        }))
        b = self.controller.peers["B"]
        before = self.current()
        b.receive(old)
        assert self.current() == before, self.current()
        assert self.state()["recent_events"][-1]["kind"] == "stale_message", self.state()
        if self.page is not None:
            from playwright.async_api import expect
            await expect(self.page.locator("#activity")).to_contain_text("Ignored stale result")
        await self.screenshot("Running", "stale-result")
        await wait_for(lambda: self.state()["queue"]["active_job_id"])
        await b.channel.close()
        await wait_for(lambda: self.state()["state"] == "Fault", 7)
        assert self.state()["fault"] in {"LINK_DISCONNECTED", "LINK_WRITE_FAILED"}, self.state()
        await self.screenshot("Fault", "tcp-disconnect", self.state()["fault"])
        await wait_for(lambda: self.current()["outcome"] == "COMPLETED", 45)
        assert (self.current()["accepted"], self.current()["rejected"]) == (7, 3), self.current()
        assert self.current()["interruptions"] == 1 and self.controller.ready, self.state()
        return None, "Replayed old completion at ingress; closed the real TCP socket; the batch resumed and completed 7/3"

    async def overload(self):
        await self.settled(await self.command("start", **{
            **DEMO_SETTINGS, "target": 20, "production_ms": 1000, "inspection_ms": 3000,
        }))
        await wait_for(lambda: self.state()["fault"] is not None, 17)
        overflow = self.current()["parts"][-1]
        assert overflow["stage"] == "overflow" and self.state()["queue"]["depth"] == 4, self.state()
        assert self.state()["fault"] == "QUEUE_FULL", self.state()
        await self.screenshot("Fault", "queue-full", "QUEUE_FULL")
        await self.settled(await self.command("stop"))
        assert self.controller.ready, self.state()
        return None, f"Four waiting slots retained; attempted enqueue of part {overflow['part_id']} raised QUEUE_FULL"


    async def timeout(self):
        board = self.controller.peers["B"]
        receive_reply = board.receive_reply

        def drop_completions(reply):
            if reply["type"] == "done" and reply["for_type"] == "inspect":
                self.controller.event("verification_drop_all", reply, reason="physical completion intentionally ignored")
            else:
                receive_reply(reply)

        board.receive_reply = drop_completions
        try:
            await self.settled(await self.command("start", **{
                **DEMO_SETTINGS, "target": 1, "production_ms": 400, "inspection_ms": 250,
            }))
            await wait_for(lambda: self.state()["fault"] == "OPERATION_TIMEOUT", 7)
            await self.screenshot("Fault", "timeout", "OPERATION_TIMEOUT")
        finally:
            board.receive_reply = receive_reply
        job = self.current()["parts"][0]["job_id"]
        sends = [json.loads(r["data_json"])["attempt"] for r in self.events()
                 if r["kind"] == "request_sent" and r["job_id"] == job]
        assert sends == [1, 2, 3], sends
        assert self.current()["accepted"] + self.current()["rejected"] == 0
        await self.settled(await self.command("stop"))
        return None, "Withheld all physical inspect completions at gateway ingress; three sends under the same ID and zero counted verdicts"

    async def heartbeat_loss(self):
        board = self.controller.peers["B"]
        receive_heartbeat = board.receive_heartbeat
        dropped = 0

        def discard(message):
            nonlocal dropped
            dropped += 1
            if dropped == 1:
                self.controller.event("verification_drop_heartbeat", message,
                                      reason="B heartbeat intentionally ignored at gateway ingress")

        await self.settled(await self.command("start", **{
            **DEMO_SETTINGS, "target": 10, "production_ms": 2000, "inspection_ms": 250,
        }))
        board.receive_heartbeat = discard
        try:
            await wait_for(lambda: self.state()["fault"] == "HEARTBEAT_TIMEOUT", 5)
            await self.screenshot("Fault", "heartbeat-timeout", "HEARTBEAT_TIMEOUT")
        finally:
            board.receive_heartbeat = receive_heartbeat
        assert dropped >= 2, dropped
        await wait_for(lambda: self.current()["outcome"] == "COMPLETED", 45)
        assert (self.current()["accepted"], self.current()["rejected"]) == (7, 3), self.current()
        return None, f"Ignored {dropped} physical B heartbeats at ingress; GUI displayed HEARTBEAT_TIMEOUT and the batch resumed"

    async def trace_batch(self, batch, inspection_times, label):
        batch_id = batch["batch_id"]
        settings = batch["settings"]
        rows = [r for r in self.events() if r["batch_id"] == batch_id]
        decoded = []
        with (self.folder / "serial.jsonl").open(encoding="utf-8") as file:
            for line in file:
                entry = json.loads(line)
                message = entry["message"] or {}
                if entry["direction"] == "rx" and message.get("type") == "part" and message.get("batch_id") == batch_id:
                    decoded.append((message["part_id"], entry["at_ms"]))
        received = dict()
        for part, at in decoded:
            received.setdefault(part, at)
        assert list(received) == list(range(1, settings["target"] + 1)), received
        part_times = list(received.values())
        part_spacing = [b - a for a, b in zip(part_times, part_times[1:])]
        config = {r["device"]: json.loads(r["data_json"])["result"] for r in rows
                  if r["kind"] == "station_stage" and r["stage"] == "completed"
                  and "result" in json.loads(r["data_json"])
                  and "ok" not in (json.loads(r["data_json"])["result"] or {})
                  and not r["job_id"]}
        assert config == {"A": {**{k: settings[k] for k in ("target", "production_ms")}, "first_part": 1},
                          "B": {k: settings[k] for k in ("inspection_ms", "k", "n")}}, config

        jobs = {p["job_id"]: str(p["part_id"]) for p in batch["parts"]}
        assert len(jobs) == settings["target"] and None not in jobs
        enqueued = [r["job_id"] for r in rows if r["kind"] == "queue_changed" and r["device"] == "A"]
        assert enqueued == list(jobs), enqueued
        actions = [r for r in rows if r["job_id"] in jobs and r["kind"] in {"request_sent", "verdict"}]
        assert [(r["kind"], r["job_id"]) for r in actions] == [
            (kind, job) for job in jobs for kind in ("request_sent", "verdict")
        ], actions
        assert all(r["part_id"] == jobs[r["job_id"]] for r in actions)
        assert max(int(r["queue_depth"]) for r in rows) <= 1 and rows[-1]["queue_depth"] == "0"

        def stats(values):
            return {"min": min(values), "median": median(values), "max": max(values), "samples": values}
        record = {"settings": settings, "batch_id": batch_id,
                  "serial_part_spacing_ms": stats(part_spacing),
                  "pcap_inspection_accepted_to_done_ms": stats(inspection_times)}
        (self.folder / f"{label}-timing.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        for name, samples in (("production_ms", part_spacing), ("inspection_ms", inspection_times)):
            assert abs(median(samples) - settings[name]) <= max(150, settings[name] * 0.15), record
        return record, f"Correlated every ID and applied config; median A spacing {median(part_spacing):.1f} ms, B accepted-to-done {median(inspection_times):.1f} ms"


async def start_capture(args):
    tool = args.wireshark_dir / "dumpcap.exe"
    process = await asyncio.create_subprocess_exec(
        str(tool), "-i", args.interface, "-f", f"tcp port {args.tcp_port}",
        "-a", "duration:85", "-w", str(args.run_dir / "inspection.pcapng"), "-q",
        stderr=asyncio.subprocess.PIPE,
    )
    await asyncio.sleep(0.6)
    if process.returncode is not None:
        _, detail = await process.communicate()
        raise RuntimeError(detail.decode(errors="replace"))
    return process


async def capture_checks(args, checks, process):
    await checks.check("physical_station_readiness", checks.ready)
    nominal = await checks.check("physical_full_batch", lambda: checks.nominal(duplicate=True))
    changed = await checks.check("runtime_rule_and_timing", lambda: checks.nominal(
        production_ms=1500, inspection_ms=600, k=0, n=4, label="runtime"))
    await checks.check("pause_resume_stop", checks.controls)
    old = await checks.check("same_id_retry", checks.retry)
    await checks.check("stale_result_and_tcp_recovery", lambda: checks.stale_and_disconnect(old))
    await checks.check("fifth_waiting_enqueue", checks.overload)
    await checks.check("bounded_timeout", checks.timeout)
    await checks.check("heartbeat_loss", checks.heartbeat_loss)
    print("Board and browser checks passed; waiting for Wireshark to finish.", flush=True)
    _, detail = await process.communicate()
    if process.returncode != 0:
        checks.record("capture", "FAIL", detail.decode(errors="replace"))
        raise RuntimeError("Wireshark capture failed")
    for batch, label in ((nominal, "baseline"), (changed, "runtime")):
        samples = annotate(args, args.run_dir, batch, simulated=False, prefix=f"{label}-")
        await checks.check(f"{label}_correlation_and_measurement",
                           lambda: checks.trace_batch(batch, samples, label))
    plot_queue(args.run_dir, nominal["batch_id"], simulated=False)
    checks.record("capture", "PASS", "Twenty physical jobs matched by ID and Wireshark frame number")
    if checks.page is not None:
        checks.record("browser_states", "PASS",
                      "Browser operated the real gateway; verified Idle, Running, Paused, Fault, completed counts, and ignored stale result")


async def run(args):
    args.simulate = False
    evidence = Evidence(args.run_dir, simulated=args.serial_only)
    process = None
    try:
        if not args.serial_only:
            process = await start_capture(args)
        async with AsyncExitStack() as resources:
            controller, _ = await resources.enter_async_context(bench(args, evidence))
            client = await resources.enter_async_context(ClientSession())
            verification = Verification(controller, client, args)
            print(f"Gateway listening at {verification.base}/. Evidence: {args.run_dir.resolve()}", flush=True)
            if args.browser:
                from playwright.async_api import async_playwright
                p = await resources.enter_async_context(async_playwright())
                browser = await p.chromium.launch(channel="msedge")
                resources.push_async_callback(browser.close)
                verification.page = await browser.new_page(viewport={"width": 1280, "height": 960})
                verification.page.set_default_timeout(8000)
                await verification.page.goto(verification.base + "/")
            if args.serial_only:
                stand_in = await connect_inspection(args.host, args.tcp_port,
                                                    key=controller.inspector.key)
                task = asyncio.create_task(stand_in.run())
                try:
                    await verification.check("serial_hello_heartbeat", verification.ready)
                    await verification.check("physical_a_parts",
                                             lambda: verification.nominal(3, 350, 100))
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            else:
                await capture_checks(args, verification, process)
                if args.keep_open:
                    print(f"Both boards ready at {verification.base}/", flush=True)
                    await asyncio.Event().wait()
    finally:
        if process and process.returncode is None:
            process.terminate()
            await process.wait()
        evidence.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--serial-port", default="COM8")
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--tcp-port", type=int, default=9000)
    parser.add_argument("--serial-only", action="store_true", help="Physical A and software B")
    parser.add_argument("--interface", help="Wireshark interface ID for hardware TCP")
    parser.add_argument("--keep-open", action="store_true")
    parser.add_argument("--browser", action="store_true", help="Drive Edge using the optional Playwright package")
    parser.add_argument("--wireshark-dir", type=Path,
                        default=Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Wireshark")
    parser.add_argument("--run-dir", type=Path, default=Path("artifacts") /
                        datetime.now().strftime("hardware-%Y%m%d-%H%M%S-%f"))
    args = parser.parse_args()
    if not args.serial_only and not args.interface:
        parser.error("--interface is required for the full hardware capture")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()