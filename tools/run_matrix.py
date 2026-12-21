"""Run or resume the physical matrix with a private Wireshark capture."""
import argparse
import asyncio
import json
from pathlib import Path
import uuid

from gateway.__main__ import bench
from gateway.evidence import Evidence


async def run(args):
    root = Path("artifacts/physical") / args.resume
    root.mkdir(exist_ok=True, parents=True)
    run_dir = root / uuid.uuid4().hex
    evidence = Evidence(run_dir, False)
    capture = await asyncio.create_subprocess_exec(
        str(args.wireshark_dir/"dumpcap.exe"), "-q", "-i", args.interface,
        "-f", "tcp port 9000 or udp port 9001 or tcp port 502 or tcp port 1883 or tcp port 8080 or tcp port 9002",
        "-i", r"\Device\NPF_Loopback", "-f", "tcp port 1883 or tcp port 8080 or tcp port 9002",
        "-w", str(run_dir/"private.pcapng"))
    print("Suite", args.resume, flush=True)
    try:
        async with bench(args, evidence) as (controller, _):
            async with asyncio.timeout(45):
                while not controller.ready or not controller.broker.client.is_connected():
                    await asyncio.sleep(.25)
            if capture.returncode is not None:
                raise RuntimeError("Capture failed")
            runner = controller.benchmark
            runner.handle(dict(action="benchmark", gateway_id=controller.gateway_id))
            runner.handle(dict(action="matrix", gateway_id=controller.gateway_id, resume=args.resume))
            await runner.task
            print(json.dumps(runner.status), flush=True)
            if runner.status["state"] != "Completed":
                raise RuntimeError("Matrix interrupted")
    finally:
        evidence.close()
        if capture.returncode is None:
            capture.terminate()
        await capture.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--interface", required=True)
    parser.add_argument("--serial-port", default="COM8")
    parser.add_argument("--resume", default=uuid.uuid4().hex, type=lambda value: uuid.UUID(value).hex)
    parser.add_argument("--wireshark-dir", type=Path, default=Path("C:/Program Files/Wireshark"))
    parser.set_defaults(http_port=8080, tcp_port=9000, simulate=False, mqtt=True)
    asyncio.run(run(parser.parse_args()))
