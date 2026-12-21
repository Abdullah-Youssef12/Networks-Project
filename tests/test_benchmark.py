import asyncio
import struct
import unittest

from gateway.benchmark import Trial, atr, matrix
from gateway.links import Modbus
from gateway.protocol import crc, read_tcp, tcp_frame


class BenchmarkTests(unittest.IsolatedAsyncioTestCase):
    def test_matrix(self):
        self.assertEqual(len(set(matrix())), 216)
        for size in (16, 64, 128):
            record = atr(1, 255, size)
            self.assertEqual(record[:8], struct.pack(">HIH", 1, 255, size))
            self.assertEqual(record[8:11], bytes([255, 0, 1]))
            self.assertEqual(crc(record[:-2]), int.from_bytes(record[-2:], "big"))
            self.assertEqual(len(record), size + 10)

    async def test_binary_then_json(self):
        reader = asyncio.StreamReader()
        record = atr(5, 0, 128)
        reader.feed_data(struct.pack(">I", len(record)) + record + tcp_frame({"v": 1}))
        self.assertEqual((await read_tcp(reader))[0], record)
        self.assertEqual((await read_tcp(reader))[0], {"v": 1})

    async def test_receive_integrity_and_duplicates(self):
        trial = Trial(("normal", "serial", 16, 10, 1), 1, True)
        await trial.run(None, lambda m: None, count=2)
        trial.receive(atr(2, 0, 16))
        trial.receive(atr(1, 0, 16))
        trial.receive(atr(1, 1, 16)[:-1])
        metrics = trial.metrics()
        self.assertEqual((metrics["valid"], metrics["duplicates"], metrics["stale"],
                          metrics["corrupt"]), (2, 1, 1, 1))

    async def test_stale_modbus(self):
        from unittest.mock import AsyncMock
        client = Modbus(None, AsyncMock())
        calls = []
        async def exchange(pdu):
            calls.append(pdu)
            if pdu[0] == 16:
                return pdu[:5]
            test = 6 if len(calls) == 2 else 7
            return bytes([3, 34]) + struct.pack(">HHI", 1, 0, 2) + atr(test, 2, 16)
        client.request = lambda pdu: asyncio.create_task(exchange(pdu))
        results = []
        await client.send(atr(7, 2, 16), results.append)
        self.assertEqual(results, [atr(7, 2, 16)])
        self.assertEqual(len(calls), 3)
