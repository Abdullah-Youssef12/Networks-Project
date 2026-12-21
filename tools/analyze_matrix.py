"""Validate the saved matrix and regenerate results and safe, indexed capture extracts."""
import argparse
import csv
import json
from pathlib import Path
import statistics
import subprocess

from gateway.benchmark import matrix, save_rows
from gateway.protocol import crc


def audit(root):
    rows = []
    for index, case in enumerate(matrix(), 1):
        path = root / f"{index:03}.json"
        if not path.exists():
            continue
        stats = json.loads(path.read_text())
        if stats["simulated"] or tuple(stats[k] for k in ("kind","protocol","size","rate","repetition")) != case:
            raise ValueError(f"Wrong experiment in {path}")
        with path.with_suffix(".csv").open(newline="") as file:
            raw = list(csv.DictReader(file))
        if len(raw) != 500 or [int(r["seq"]) for r in raw] != list(range(500)):
            raise ValueError(f"Incomplete raw sequence in {path}")
        valid = 0
        for item in raw:
            if item["rtt_ms"] and float(item["rtt_ms"]) <= 1000:
                data = bytes.fromhex(item["rx_hex"])
                seq = int(item["seq"])
                if (int.from_bytes(data[:2],"big") != stats["test_id"]
                        or int.from_bytes(data[2:6],"big") != seq
                        or int.from_bytes(data[6:8],"big") != case[2]
                        or data[8:-2] != bytes((seq+i) % 256 for i in range(case[2]))
                        or crc(data[:-2]) != int.from_bytes(data[-2:],"big")):
                    raise ValueError(f"Integrity mismatch in {path} sequence {seq}")
                valid += 1
        if valid != stats["valid"]:
            raise ValueError(f"Count mismatch in {path}")
        # A dispatch time is recorded for every scheduled slot, including failures.
        # Expose successful local submissions separately from the attempted rate.
        span = float(raw[-1]["sent_s"]) - float(raw[0]["sent_s"])
        sent = sum((2 if item["fault"] == "duplicate" else 1)
                   for item in raw if item["fault"] != "omit" and not item["error"])
        stats["submitted_min"] = sent
        stats["submitted_min_hz"] = sent / (span + 1/stats["rate"])
        stats["injected_corrupt"] = sum(item["fault"] == "corrupt" for item in raw)
        stats["injected_omit"] = sum(item["fault"] == "omit" for item in raw)
        rows.append(stats)
    if not rows:
        raise ValueError("No physical trials found")
    attempts = []
    for path in sorted(root.glob("[0-9][0-9][0-9]-*.csv")):
        with path.open(newline="") as file:
            records = list(csv.DictReader(file))
        case = matrix()[int(path.name[:3])-1]
        attempts.append(dict(file=path.name, kind=case[0], protocol=case[1], size=case[2],
                             rate=case[3], scheduled=len(records),
                             valid=sum(bool(row["rtt_ms"]) and float(row["rtt_ms"]) <= 1000 for row in records)))
    if attempts:
        save_rows(root / "extra-attempts.csv", attempts)
    save_rows(root / "audited.csv", rows)
    print(f"Audited {len(rows)}/216 physical runs, {len(rows)*500} records")
    return rows


def chart(root, rows):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    labels = ["serial", "tcp", "udp", "mqtt0", "mqtt1", "modbus"]
    summary = []
    for name in labels:
        normal = [r for r in rows if r["kind"] == "normal" and r["protocol"] == name]
        recovery = [r["recovery_s"] for r in rows if r["kind"] == "fault"
                    and r["protocol"] == name and r["recovery_s"] is not None]
        if normal:
            item = dict(protocol=name, runs=len(normal), recoveries=len(recovery),
                        recovery_s=statistics.median(recovery) if recovery else None)
            for key in ("p95_ms", "mean_ms", "jitter_ms", "goodput_Bps", "success_pct", "achieved_hz"):
                item[key] = statistics.mean(r[key] for r in normal)
            summary.append(item)
    if not summary:
        return
    save_rows(root/"comparison.csv", summary)
    for kind in ("normal", "fault"):
        subset = [r for r in rows if r["kind"] == kind]
        if not subset:
            continue
        fig, axes = plt.subplots(2, 2, figsize=(14, 8), layout="constrained")
        metrics = [("p95_ms", "P95 RTT (ms)"), ("success_pct", "On-time responses (%)"),
                   ("goodput_Bps", "Goodput (bytes/s)"), ("jitter_ms", "Jitter (ms)")]
        if kind == "fault":
            metrics[-1] = ("recovery_s", "Recovery (s)")
        for axis, (key, title) in zip(axes.flat, metrics):
            conditions = [(size, rate) for size in (16,64,128) for rate in (10,50)]
            for name in labels:
                values = []
                for size, rate in conditions:
                    v = [r[key] for r in subset if r["protocol"] == name and r["size"] == size
                         and r["rate"] == rate and r[key] is not None]
                    values.append(statistics.mean(v) if v else float("nan"))
                if any(r["protocol"] == name for r in subset):
                    axis.plot(range(6), values, marker="o", label=name.upper())
            axis.set_xticks(range(6), [f"{s} B\n{r} Hz" for s,r in conditions])
            axis.set_title(title)
            axis.grid(alpha=.25)
        axes[0,0].legend(ncol=2, fontsize=8)
        fig.suptitle(f"Physical {kind} trials · means across repetitions ({len(subset)}/108 runs)")
        fig.savefig(root/f"{kind}.png", dpi=180)
        plt.close(fig)


def annotate(path, tools):
    # Only full benchmark records and production data on the four station ports.
    # Exclude CONNECT and WebSocket credentials, including coalesced segments.
    display = ('tcp.port == 9000 || udp.port == 9001 || tcp.port == 502 || '
               '(tcp.port == 1883 && mqtt.msgtype == 3 && mqtt.topic contains "mct431/benchmark/" '
               '&& !(mqtt.msgtype == 1) && tcp.len <= 200 && (tcp.payload[0] == 0x30 || tcp.payload[0] == 0x32 || tcp.payload[0] == 0x3a))')
    public = path.with_name("stations.pcapng")
    subprocess.run([str(tools/"tshark.exe"), "-r", str(path), "-Y", display,
                    "-w", str(public)], check=True)
    secrets = list(json.loads(Path(".local/accounts.json").read_text()).values())
    with public.open("rb") as source:
        tail = b""
        while chunk := source.read(1024*1024):
            if any(s.encode() in tail+chunk for s in secrets):
                source.close()
                public.unlink(missing_ok=True)
                raise RuntimeError("Credentials found in capture")
            tail = chunk[-128:]
    fields = ["frame.number", "frame.time_relative", "ip.src", "ip.dst", "tcp.srcport",
              "tcp.dstport", "udp.srcport", "udp.dstport", "mqtt.topic", "mqtt.qos",
              "modbus.func_code", "_ws.col.Info"]
    command = [str(tools/"tshark.exe"), "-r", str(public), "-T", "fields",
               "-E", "header=y", "-E", "separator=,", "-E", "quote=d"]
    for field in fields:
        command.extend(["-e", field])
    with path.with_name("frame-index.csv").open("wb") as output:
        subprocess.run(command, stdout=output, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", type=Path)
    parser.add_argument("--captures", action="store_true")
    parser.add_argument("--wireshark-dir", type=Path, default=Path("C:/Program Files/Wireshark"))
    args = parser.parse_args()
    chart(args.suite, audit(args.suite))
    if args.captures:
        for capture in args.suite.glob("*/private.pcapng"):
            annotate(capture, args.wireshark_dir)
