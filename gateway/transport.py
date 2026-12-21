"""Async TCP and SLIP channels with injectable serial byte streams."""

import asyncio
from contextlib import suppress

from .protocol import ProtocolError, SlipDecoder, read_atr, read_tcp, slip_frame, tcp_frame


class BenchmarkChannel:
    receive_test = None

    async def send_test(self, record):
        if isinstance(self, TcpChannel):
            raw = len(record).to_bytes(4, "big") + record
            async with self.lock, asyncio.timeout(1):
                self.writer.write(raw)
                await self.writer.drain()
        else:
            escaped = record.replace(bytes([219]), bytes([219, 221])).replace(bytes([192]), bytes([219, 220]))
            raw = bytes([192]) + escaped + bytes([192])
            async with self.lock:
                await self.stream.write(raw)
        return raw


class TcpChannel(BenchmarkChannel):
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.lock = asyncio.Lock()

    async def run(self, receive, trace):
        while True:
            message, raw = await read_tcp(self.reader)
            if isinstance(message, bytes):
                if self.receive_test:
                    self.receive_test(message)
                continue
            trace("rx", raw, message, None, None)
            receive(message)

    async def send(self, message, trace):
        raw = tcp_frame(message)
        async with self.lock, asyncio.timeout(1):
            self.writer.write(raw)
            await self.writer.drain()
            trace("tx", raw, message, None, None)

    async def close(self):
        self.writer.close()
        with suppress(OSError, TimeoutError):
            async with asyncio.timeout(1):
                await self.writer.wait_closed()


class SerialChannel(BenchmarkChannel):
    def __init__(self, stream):
        self.stream = stream
        self.seq = 0
        self.lock = asyncio.Lock()
        self.decoder = SlipDecoder()

    async def run(self, receive, trace):
        last_seq = None
        clock = asyncio.get_running_loop().time
        while True:
            data = await self.stream.read()
            if data:
                trace("rx_bytes", data, None, None, None)
            for record, error in self.decoder.feed(data, clock()):
                if error is not None:
                    trace("discard", b"", None, None, error)
                    continue
                if len(record) >= 2 and record[:2] != bytes(2):
                    if self.receive_test:
                        self.receive_test(record)
                    continue
                try:
                    message, seq = read_atr(record)
                except ProtocolError as error:
                    trace("discard", record, None, None, str(error))
                    continue
                gap = last_seq is not None and seq != (last_seq + 1) % 2**32
                trace("rx", record, message, seq, "sequence discontinuity" if gap else None)
                last_seq = seq
                receive(message)

    async def send(self, message, trace):
        async with self.lock:
            seq = self.seq
            raw = slip_frame(message, seq)
            self.seq = (seq + 1) % 2**32
            await self.stream.write(raw)
            trace("tx", raw, message, seq, None)

    async def close(self):
        await self.stream.close()


class UsbStream:
    def __init__(self, port):
        self.port = port
        self.read_lock = asyncio.Lock()
        self.closing = False

    @classmethod
    async def open(cls, port):
        import serial
        stream = await asyncio.to_thread(
            serial.Serial, port, baudrate=115200, timeout=0.05, write_timeout=0.5,
            xonxoff=False, rtscts=False, dsrdtr=False,
        )
        return cls(stream)

    async def read(self):
        async with self.read_lock:
            if self.closing:
                raise EOFError("USB channel closed")
            return await asyncio.to_thread(self.port.read, self.port.in_waiting or 1)

    async def write(self, data):
        worker = asyncio.create_task(asyncio.to_thread(self.port.write, data))
        try:
            count = await asyncio.shield(worker)
        except asyncio.CancelledError:
            # Keep the surrounding write lock until a blocking OS write ends.
            await asyncio.gather(worker, return_exceptions=True)
            raise
        if count != len(data):
            raise OSError("partial USB serial write")

    async def close(self):
        self.closing = True
        async with self.read_lock:
            await asyncio.to_thread(self.port.close)


class MemoryStream:
    """Duplex serial stand-in. Each write is split into independent reads."""

    def __init__(self, incoming, outgoing):
        self.incoming = incoming
        self.outgoing = outgoing
        self.closed = False

    async def read(self):
        try:
            data = await asyncio.wait_for(self.incoming.get(), 0.05)
        except TimeoutError:
            return b""
        if data is None:
            raise EOFError("serial peer closed")
        return data

    async def write(self, data):
        if self.closed:
            raise OSError("serial stream closed")
        for first in range(0, len(data), 31):
            self.outgoing.put_nowait(data[first:first + 31])

    async def close(self):
        if not self.closed:
            self.closed = True
            self.outgoing.put_nowait(None)


def serial_pair():
    left, right = asyncio.Queue(), asyncio.Queue()
    return SerialChannel(MemoryStream(left, right)), SerialChannel(MemoryStream(right, left))
