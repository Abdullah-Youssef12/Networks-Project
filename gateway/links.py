"""Independent benchmark I/O, with production heartbeat channels left running."""
import asyncio
import socket
import struct
from contextlib import asynccontextmanager

from .mqtt import REQUEST


class Modbus:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.tx = 0
        self.pending = {}
        self.buffer = bytearray()

    def request(self, pdu):
        self.tx = (self.tx + 1) % 65536
        future = asyncio.get_running_loop().create_future()
        self.pending[self.tx] = future
        header = struct.pack(">HHHB", self.tx, 0, len(pdu)+1, 1)
        self.buffer.extend(header + pdu)
        if pdu[0] == 3:
            self.writer.write(bytes(self.buffer))
            self.buffer.clear()
        return future

    async def read_replies(self):
        try:
            while True:
                header = await self.reader.readexactly(7)
                tx, protocol, size, unit = struct.unpack(">HHHB", header)
                if protocol or unit != 1 or not 2 <= size <= 254:
                    raise ValueError("Invalid Modbus response")
                data = await self.reader.readexactly(size-1)
                waiter = self.pending.pop(tx, None)
                if waiter is not None and not waiter.done():
                    waiter.set_result(data)
        finally:
            for waiter in self.pending.values():
                if not waiter.done():
                    waiter.set_result(b"")
            self.pending.clear()

    def read_result(self, size):
        return self.request(struct.pack(">BHH", 3, 100, size//2))

    async def send(self, data, receive):
        async with asyncio.timeout(1):
            block = b"\x00\x01" + data
            write = struct.pack(">BHHB", 16, 0, len(block)//2, len(block)) + block
            # Queue each write/read pair adjacently on the ordered TCP stream.
            size = 8 + len(data)
            written = self.request(write)
            read = self.read_result(size)
            await self.writer.drain()
            if await written != write[:5]:
                raise ValueError("Modbus FC16 failed")
            while True:
                result = await read
                if len(result) != size+2 or result[:2] != bytes([3, size]):
                    raise ValueError("Modbus FC03 failed")
                accepted, error, seq = struct.unpack(">HHI", result[2:10])
                if error:
                    raise ValueError("ATR rejected by Modbus server")
                if accepted == 1 and seq == int.from_bytes(data[2:6], "big") and result[10:16] == data[:6]:
                    receive(result[10:])
                    return
                await asyncio.sleep(.005)
                read = self.read_result(size)


@asynccontextmanager
async def link(controller, protocol, receive, simulated):
    if simulated:
        async def echo(record):
            await asyncio.sleep(.003)
            from .benchmark import atr
            test, seq, size = struct.unpack(">HIH", record[:8])
            if record == atr(test, seq, size):
                receive(record)
        yield echo
        return
    if protocol in ("serial", "tcp"):
        channel = controller.peers["A" if protocol == "serial" else "B"].channel
        if not channel:
            raise ConnectionError("Station disconnected")
        channel.receive_test = receive
        try:
            yield channel.send_test
        finally:
            channel.receive_test = None
        return
    if protocol.startswith("mqtt"):
        broker = controller.broker
        if not broker or not broker.client.is_connected():
            raise ConnectionError("Authenticated MQTT gateway required")
        broker.receive_test = receive

        async def publish(record):
            receipt = broker.client.publish(REQUEST, record, qos=int(protocol[-1]))
            if receipt.rc:
                raise ConnectionError("Publish failed")
            return receipt
        try:
            yield publish
        finally:
            broker.receive_test = None
        return
    channel = controller.peers["B"].channel
    if not channel:
        raise ConnectionError("Inspector disconnected")
    host = channel.writer.get_extra_info("peername")[0]
    if protocol == "modbus":
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, 502), 3)
        client = Modbus(reader, writer)
        listener = asyncio.create_task(client.read_replies())
        try:
            yield lambda data: client.send(data, receive)
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
            writer.close()
        return
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.setblocking(False)
        udp.connect((host, 9001))

        async def listen():
            while True:
                receive(await loop.sock_recv(udp, 1024))

        task = asyncio.create_task(listen())
        try:
            yield lambda data: loop.sock_sendall(udp, data)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
