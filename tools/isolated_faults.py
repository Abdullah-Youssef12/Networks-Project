"""Short physical spot checks, kept separate from the timed comparison."""
import argparse
import asyncio
from pathlib import Path

from gateway.__main__ import bench
from gateway.benchmark import Trial, atr, save_rows
from gateway.evidence import Evidence
from gateway.links import Modbus
from gateway.protocol import new_id


async def check(args):
    evidence = Evidence(args.run_dir, False)
    results = []
    try:
        async with bench(args, evidence) as (controller, _):
            async with asyncio.timeout(30):
                while not controller.ready:
                    await asyncio.sleep(.1)
            controller.mode = "benchmark"
            for index, fault in enumerate(("omit", "duplicate", "corrupt", "delay", "disconnect"), 1):
                trial = Trial(("fault", "tcp", 16, 10, 1), 2000+index, False)
                trial.faults = {4: fault}
                result = await trial.run(controller, lambda metrics: None, count=20)
                save_rows(args.run_dir / f"{fault}.csv", trial.rows)
                row = trial.rows[4]
                observed = {
                    "omit": not row["rx_hex"],
                    "duplicate": row["duplicates"] == 1,
                    "corrupt": not row["rx_hex"],
                    "delay": row["late"] == 1,
                    "disconnect": trial.recovery is not None,
                }
                results.append({"case": fault, "passed": observed[fault] and result["valid"] >= 19,
                                "valid": result["valid"], "recovery_s": trial.recovery})
            host = controller.peers["B"].channel.writer.get_extra_info("peername")[0]
            reader, writer = await asyncio.open_connection(host, 502)
            try:
                client = Modbus(reader, writer)
                listener = asyncio.create_task(client.read_replies())
                old, new = atr(2300, 0, 16), atr(2301, 0, 16)
                received = []
                await client.send(old, received.append)
                stale = await client.request(bytes([3, 0, 100, 0, 17]))
                if stale[10:] != old:
                    raise RuntimeError("No old register response")
                original = client.request
                count = 0

                def replay(pdu):
                    nonlocal count
                    if pdu[0] == 3:
                        count += 1
                        if count == 1:
                            writer.write(bytes(client.buffer))
                            client.buffer.clear()
                            reply = asyncio.get_running_loop().create_future()
                            reply.set_result(stale)
                            return reply
                    return original(pdu)

                client.request = replay
                await client.send(new, received.append)
                results.append({"case": "stale_modbus", "passed": received == [old, new] and count == 2,
                                "valid": len(received), "recovery_s": None})
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)
                writer.close()
                await writer.wait_closed()
    finally:
        if results:
            save_rows(args.run_dir / "checks.csv", results)
        evidence.close()
    if len(results) != 6 or not all(row["passed"] for row in results):
        raise RuntimeError("Review isolated checks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--serial-port", default="COM8")
    parser.add_argument("--run-dir", type=Path, default=Path("artifacts") / ("faults-" + new_id()))
    parser.set_defaults(http_port=8080, tcp_port=9000, simulate=False, mqtt=False)
    asyncio.run(check(parser.parse_args()))
