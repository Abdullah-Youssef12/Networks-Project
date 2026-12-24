"""Start the physical gateway or the identically framed software bench."""

import argparse
import asyncio
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from aiohttp import web

from .controller import Controller
from .evidence import Evidence
from .secure import load_key
from .simulator import SoftwareStation, connect_inspection
from .transport import SerialChannel, TcpChannel, UsbStream, serial_pair
from .tunnel import Tunnel
from .web import create_app


@asynccontextmanager
async def bench(args, evidence, *, drop_a=None, drop_b=None):
    controller = Controller(evidence)
    key = getattr(args, "key", None) or (secrets.token_bytes(32) if args.simulate else load_key())
    controller.inspector.key = key
    from .benchmark import Benchmark
    controller.benchmark = Benchmark(controller, args.simulate)
    if getattr(args, "mqtt", False):
        from .mqtt import Broker
        controller.broker = Broker(controller, args.host)
    tasks = set()
    tcp_writers = set()
    stations = {}

    def background(coro):
        task = asyncio.create_task(coro)
        tasks.add(task)
        return task

    async def accept(reader, writer):
        try:
            await controller.peers["B"].attach(TcpChannel(reader, writer, controller.inspector.cipher()))
        finally:
            tcp_writers.discard(writer)

    def tcp_connected(reader, writer):
        tcp_writers.add(writer)
        task = background(accept(reader, writer))
        task.add_done_callback(tasks.discard)

    async def connect_serial():
        while True:
            try:
                stream = await UsbStream.open(args.serial_port)
                await controller.peers["A"].attach(SerialChannel(stream))
            except OSError as error:
                controller.event("serial_unavailable", {"device": "A"}, error=str(error))
            await asyncio.sleep(1)

    async def run_inspector(stations, port, drop, key):
        """Keep a software inspector present across sleep and firmware restarts."""
        while True:
            station = stations["B"]
            await station.run()
            if not station.restart_after:
                return
            await asyncio.sleep(station.restart_after)
            stations["B"] = await connect_inspection("127.0.0.1", port, drop, key=key,
                                                     previous=station)

    tcp = await asyncio.start_server(tcp_connected, args.host, args.tcp_port)
    tcp_port = tcp.sockets[0].getsockname()[1]
    runner = web.AppRunner(create_app(controller), shutdown_timeout=1)
    try:
        await runner.setup()
        site = web.TCPSite(runner, args.host, args.http_port)
        await site.start()
        background(controller.run_clock())
        if args.simulate:
            gateway_serial, station_serial = serial_pair()
            stations["A"] = SoftwareStation("A", station_serial, drop_a)
            background(controller.peers["A"].attach(gateway_serial))
            background(stations["A"].run())
            stations["B"] = await connect_inspection("127.0.0.1", tcp_port, drop_b, key=key)
            background(run_inspector(stations, tcp_port, drop_b, key))
        else:
            background(connect_serial())
        if getattr(args, "relay", False):
            def moved(url):
                controller.inspector.relay_url = url
                controller.event("relay_tunnel", url=url)
            tunnel = Tunnel(moved)
            background(tunnel.run())
        yield controller, stations
    finally:
        await controller.benchmark.close()
        if controller.broker:
            controller.broker.close()
        tcp.close()
        await runner.cleanup()
        await controller.close()
        for writer in tcp_writers:
            writer.close()
        remaining = tuple(tasks)
        for task in remaining:
            task.cancel()
        await asyncio.gather(*remaining, return_exceptions=True)
        await tcp.wait_closed()


async def serve(args):
    evidence = Evidence(args.run_dir, args.simulate)
    try:
        async with bench(args, evidence):
            mode = "SIMULATED ESP32s" if args.simulate else "PHYSICAL STATION LINKS"
            print(f"{mode} | HTTP {args.host}:{args.http_port} | TCP {args.host}:{args.tcp_port}", flush=True)
            print(f"Evidence: {args.run_dir.resolve()}", flush=True)
            await asyncio.Event().wait()
    finally:
        evidence.close()


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", action="store_true")
    mode.add_argument("--serial-port", help="ESP32 A COM port, such as COM4")
    parser.add_argument("--mqtt", action="store_true", help="Connect to authenticated broker at --host")
    parser.add_argument("--relay", action="store_true",
                        help="Offer a second-network path through a Cloudflare tunnel (implies --mqtt)")
    parser.add_argument("--host", default=None, help="Bind address")
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--tcp-port", type=int, default=9000)
    parser.add_argument("--run-dir", type=Path)
    args = parser.parse_args()
    args.mqtt = args.mqtt or args.relay
    if args.relay and args.host in (None, "0.0.0.0"):
        parser.error("--relay needs --host with the laptop's LAN address, where the lab broker listens")
    if args.host is None:
        args.host = "127.0.0.1" if args.simulate else "0.0.0.0"
    if args.run_dir is None:
        args.run_dir = Path("artifacts") / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    if args.simulate and args.host not in {"127.0.0.1", "0.0.0.0"}:
        parser.error("simulation requires 127.0.0.1 or 0.0.0.0 for the local TCP client")
    return args


if __name__ == "__main__":
    try:
        asyncio.run(serve(parse_args()))
    except KeyboardInterrupt:
        pass
