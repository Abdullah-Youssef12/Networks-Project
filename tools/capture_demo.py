"""Run a complete simulated batch and correlate it with an Npcap capture."""

import argparse
import asyncio
import csv
import json
import os
import struct
import subprocess
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from aiohttp import ClientSession

from gateway.__main__ import bench
from gateway.evidence import Evidence
from gateway.protocol import MAX_BODY, decode, new_id
from gateway.secure import Cipher, FROM_GATEWAY, FROM_STATION, MAGIC, OVERHEAD, load_key


DEMO_SETTINGS = {"target": 10, "production_ms": 1000, "inspection_ms": 250, "k": 1, "n": 3}


async def run_batch(args, evidence):
    config = SimpleNamespace(host="127.0.0.1", tcp_port=args.tcp_port,
                             http_port=args.http_port, simulate=True,
                             key=load_key(create=True))
    async with bench(config, evidence), ClientSession() as client:
        base = f"http://127.0.0.1:{args.http_port}"
        async with client.ws_connect(base + "/ws") as socket, asyncio.timeout(17):
            while True:
                message = await socket.receive_json()
                if message["type"] == "snapshot" and message["ready"]:
                    break
            command = {"action": "start", "cmd_id": new_id(), "gateway_id": message["gateway_id"],
                       "settings": DEMO_SETTINGS}
            async with client.post(base + "/api/commands", json=command) as response:
                if response.status != 202:
                    raise RuntimeError(await response.text())
            while True:
                message = await socket.receive_json()
                batch = message.get("batch")
                if batch and batch["outcome"]:
                    break
    if (batch["outcome"], batch["produced"], batch["accepted"], batch["rejected"]) != ("COMPLETED", 10, 7, 3):
        raise RuntimeError(f"Unexpected batch outcome: {batch}")
    if [p["part_id"] for p in batch["parts"] if p["verdict"] == "FAIL"] != [2, 5, 8]:
        raise RuntimeError("Unexpected failed part IDs")
    return batch


def readable(body, key):
    """Decrypt a captured station message with the lab key, whichever side sent it."""
    if body[0] != MAGIC:
        return decode(body)
    try:
        return decode(Cipher(key, FROM_GATEWAY).open(body)[0])
    except ValueError:
        return decode(Cipher(key, FROM_STATION).open(body)[0])


def reassemble(segments, key=None):
    """Reassemble one direction, retaining frame numbers across segment boundaries."""
    records = []
    buffer = bytearray()
    spans = []
    cursor = None
    for seq, frame, payload in sorted(segments):
        if cursor is None:
            cursor = seq
        skip = max(0, cursor - seq)
        if skip >= len(payload):
            continue
        if seq > cursor:
            raise RuntimeError("Capture is missing TCP payload bytes")
        buffer.extend(payload[skip:])
        spans.append((len(buffer), frame))
        cursor = seq + len(payload)
    offset = 0
    first_span = 0
    while offset < len(buffer):
        if len(buffer) - offset < 4:
            raise RuntimeError("Capture ended in a length prefix")
        size, = struct.unpack_from(">I", buffer, offset)
        end = offset + 4 + size
        if not 1 <= size <= MAX_BODY + OVERHEAD or end > len(buffer):
            raise RuntimeError("Invalid or truncated application record in capture")
        message = readable(bytes(buffer[offset + 4:end]), key)
        while spans[first_span][0] <= offset:
            first_span += 1
        frames = []
        for limit, frame in spans[first_span:]:
            frames.append(frame)
            if limit >= end:
                break
        records.append((frames, message))
        offset = end
    return records


def annotate(args, folder, batch, *, simulated=True, prefix=""):
    command = [str(args.wireshark_dir / "tshark.exe"), "-r", str(folder / "inspection.pcapng"),
               "-Y", f"tcp.port == {args.tcp_port} && tcp.len > 0", "-T", "fields"]
    for field in ("frame.number", "tcp.stream", "tcp.srcport", "tcp.seq_raw", "tcp.payload", "frame.time_relative"):
        command.extend(("-e", field))
    output = subprocess.run(command, check=True, capture_output=True, text=True, timeout=20).stdout
    directions = defaultdict(list)
    frame_time = {}
    for line in output.splitlines():
        frame, stream, source, seq, payload, at = line.split("\t")
        frame_time[int(frame)] = float(at)
        directions[(stream, source)].append((int(seq), int(frame), bytes.fromhex(payload.replace(":", ""))))
    observed = defaultdict(dict)
    key = load_key()
    for (stream, _), segments in directions.items():
        for frames, message in reassemble(segments, key):
            if message.get("batch_id") != batch["batch_id"] or "job_id" not in message:
                continue
            stage = message.get("stage", message["type"])
            observed[message["job_id"]][stage] = (stream, frames, message)

    rows = []
    for part in batch["parts"]:
        job_id = part["job_id"]
        stages = observed[job_id]
        if stages.keys() != {"inspect", "delivered", "accepted", "done"}:
            raise RuntimeError(f"Missing request/ACK/result for {job_id}")
        verdict = stages["done"][2]["result"]["verdict"]
        if verdict != part["verdict"] or any(m["part_id"] != part["part_id"] for _, _, m in stages.values()):
            raise RuntimeError(f"Capture and controller disagree for {job_id}")
        numbers = [", ".join(map(str, stages[s][1])) for s in ("inspect", "delivered", "accepted", "done")]
        accepted_at = frame_time[stages["accepted"][1][-1]]
        done_at = frame_time[stages["done"][1][-1]]
        rows.append([part["part_id"], job_id, stages["inspect"][0], *numbers, verdict,
                     round((done_at - accepted_at) * 1000, 1)])
    header = ["part_id", "job_id", "tcp_stream", "inspect_frames", "delivered_frames",
              "accepted_frames", "done_frames", "verdict", "inspection_observed_ms"]
    with (folder / f"{prefix}frame-index.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(header)
        writer.writerows(rows)
    lines = [
        f"# {'Simulated' if simulated else 'Physical'} TCP inspection exchange", "",
        f"Batch ID `{batch['batch_id']}`", "",
        ("ESP32 A used the framed serial stand-in. ESP32 B used the software TCP station."
         if simulated else "ESP32 A used physical USB serial. ESP32 B used TCP over Wi-Fi."),
        f"Open `inspection.pcapng` and filter `tcp.port == {args.tcp_port}`.",
        "Station messages are AES-256-GCM encrypted on the wire; this tool decrypted them with the lab key.",
        "The frame index gives the request,",
        "received ACKs and completed verdict for every job.", "",
        "| Part | Job ID | TCP stream | Request | Delivered | Accepted | Done | Verdict | Accepted to done (ms) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | ---: |",
        *("| " + " | ".join(map(str, row)) + " |" for row in rows),
        "", (f"Result: {batch['produced']} produced, {batch['accepted']} PASS, {batch['rejected']} FAIL. "
             f"FAIL parts: {', '.join(str(p['part_id']) for p in batch['parts'] if p['verdict'] == 'FAIL')}."),
        "", "The waiting queue stayed shallow because the inspection time was below the production interval.",
        "At millisecond resolution, arrival and immediate dispatch can share a timestamp. The CSV retains both events.",
    ]
    (folder / f"{prefix}annotation.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [row[-1] for row in rows]


def plot_queue(folder, batch_id, *, simulated=True):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    with (folder / "events.csv").open(newline="", encoding="utf-8") as file:
        events = [row for row in csv.DictReader(file) if row["batch_id"] == batch_id]
    first = int(events[0]["at_ms"])
    times = [(int(row["at_ms"]) - first) / 1000 for row in events]
    depths = [int(row["queue_depth"]) for row in events]
    fig, ax = plt.subplots(figsize=(8, 3.2), layout="constrained")
    ax.step(times, depths, where="post", color="#08756b", linewidth=1.4, label="Waiting depth")
    ax.scatter([t for t, d in zip(times, depths) if d], [d for d in depths if d],
               color="#08756b", marker=".", s=18, label="Observed nonzero depth")
    ax.axhline(4, color="#b43a35", linestyle="--", label="Capacity")
    ax.set(xlabel="Time from batch acceptance (s)", ylabel="Waiting parts",
           title=f"{'Simulated' if simulated else 'Physical'} batch · gateway inspection queue",
           yticks=range(5), ylim=(-0.2, 4.4))
    ax.grid(axis="y", alpha=0.2)
    ax.legend(loc="center right", frameon=False)
    fig.savefig(folder / "queue-depth.png", dpi=160)
    plt.close(fig)


async def capture(args):
    folder = args.run_dir.resolve()
    evidence = Evidence(folder, simulated=True)
    try:
        command = [str(args.wireshark_dir / "dumpcap.exe"), "-i", args.interface,
                   "-f", f"tcp port {args.tcp_port}", "-a", "duration:18",
                   "--capture-comment", "SIMULATED ESP32 stations on Windows loopback",
                   "-w", str(folder / "inspection.pcapng"), "-q"]
        process = await asyncio.create_subprocess_exec(*command, stderr=asyncio.subprocess.PIPE)
        try:
            await asyncio.sleep(0.8)
            if process.returncode is not None:
                _, error = await process.communicate()
                raise RuntimeError(error.decode(errors="replace"))
            batch = await run_batch(args, evidence)
            _, error = await asyncio.wait_for(process.communicate(), 20)
            if process.returncode:
                raise RuntimeError(error.decode(errors="replace"))
        finally:
            if process.returncode is None:
                process.terminate()
                await process.wait()
    finally:
        evidence.close()
    (folder / "batch.json").write_text(json.dumps(batch, indent=2) + "\n", encoding="utf-8")
    annotate(args, folder, batch)
    plot_queue(folder, batch["batch_id"])
    print(f"Verified 10 TCP job exchanges and 7 PASS / 3 FAIL. Evidence: {folder}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--tcp-port", type=int, default=9000)
    parser.add_argument("--interface", default=r"\Device\NPF_Loopback")
    parser.add_argument("--wireshark-dir", type=Path,
                        default=Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Wireshark")
    parser.add_argument("--run-dir", type=Path, default=Path("artifacts") /
                        datetime.now().strftime("sim-capture-%Y%m%d-%H%M%S-%f"))
    asyncio.run(capture(parser.parse_args()))


if __name__ == "__main__":
    main()
