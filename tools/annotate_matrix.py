"""Mark matching sequence-zero request/reply pairs in the filtered station captures."""
import argparse
import csv
import subprocess
from pathlib import Path


def mark(root, capture, tools):
    records = {}
    with (root / "audited.csv").open() as source:
        for i, row in enumerate(csv.DictReader(source), 1):
            if row["protocol"] == "serial":
                continue
            with (root / f"{i:03}.csv").open() as data:
                first = next(csv.DictReader(data))
            if first["rx_hex"] == first["tx_hex"]:
                records[int(row["test_id"])] = bytes.fromhex(first["tx_hex"]), row, i
    fields = ["frame.number", "tcp.srcport", "tcp.dstport", "tcp.payload", "udp.payload", "udp.srcport"]
    command = [str(tools / "tshark.exe"), "-r", str(capture), "-T", "fields"]
    for key in fields:
        command.extend(["-e", key])
    requests, pairs = {}, {}
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as proc:
        for line in proc.stdout:
            frame, src, dst, tcp, udp, usrc = line.rstrip("\n").split("\t")
            raw = bytes.fromhex((udp or tcp).split(",")[0])
            if not raw or not udp and not {src,dst}.intersection({"502","9000","1883"}):
                continue
            # Locate complete ATRs even when multiple Modbus PDUs share a segment.
            pos = raw.find(bytes(4), 2)
            while pos >= 2:
                test = int.from_bytes(raw[pos-2:pos], "big")
                if test in records and raw.startswith(records[test][0], pos-2):
                    atr, row, run = records[test]
                    protocol = row["protocol"]
                    key = protocol, row["kind"]
                    if key in pairs:
                        break
                    if protocol.startswith("mqtt"):
                        if b"mct431/benchmark/request" in raw:
                            reply = False
                        elif b"mct431/benchmark/response" in raw:
                            reply = True
                        else:
                            break
                    else:
                        reply = usrc == "9001" if udp else src == "502" or dst == "9000"
                    label = f"Run {run:03} {key[1]} {protocol} test={test} seq=0 {row['size']} B {row['rate']} Hz"
                    if not reply:
                        requests.setdefault(test, (frame, label))
                    elif test in requests:
                        pairs[key] = requests[test][0], frame, label
                    break
                pos = raw.find(bytes(4), pos+1)
        if proc.wait():
            raise RuntimeError(capture)
    args = [str(tools / "editcap.exe")]
    with capture.with_name("annotations.csv").open("w", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["request_frame","response_frame","description"])
        for request, response, label in pairs.values():
            writer.writerow([request,response,label])
            args.extend(["-a",f"{request}:{label} request. See reply frame {response}.",
                         "-a",f"{response}:{label} matching ATR. See request frame {request}."])
    subprocess.run(args + [str(capture),str(capture.with_name("annotated.pcapng"))], check=True)
    print(capture.parent.name, list(pairs), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("suite", type=Path)
    parser.add_argument("--wireshark-dir", type=Path, default=Path("C:/Program Files/Wireshark"))
    args = parser.parse_args()
    for path in args.suite.glob("*/stations.pcapng"):
        mark(args.suite, path, args.wireshark_dir)
