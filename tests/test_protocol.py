import asyncio
import struct
import unittest

from gateway.protocol import (ProtocolError, SlipDecoder, crc, decode, new_id, read_atr,
                              read_tcp, slip_frame, tcp_frame, validate)


class CodecTests(unittest.TestCase):
    def test_independent_crc_and_slip_fixtures(self):
        self.assertEqual(crc(b"123456789"), 0x29B1)
        fixture = bytes.fromhex("c0 00 00 00 00 00 00 00 02 7b 7d f4 db dc c0")
        self.assertEqual(slip_frame({}, 0), fixture)
        decoder = SlipDecoder()
        self.assertEqual(list(decoder.feed(fixture[:7], 1)), [])
        records = list(decoder.feed(fixture[7:] + fixture, 1.01))
        self.assertEqual([read_atr(record) for record, _ in records], [({}, 0), ({}, 0)])

    def test_crc_failure_and_decoder_resync(self):
        good = slip_frame({"value": "a"}, 219)
        bad = good.replace(b'"a"', b'"b"')
        records = list(SlipDecoder().feed(b"boot log" + bad + good, 1))
        with self.assertRaisesRegex(ProtocolError, "CRC"):
            read_atr(records[0][0])
        self.assertEqual(read_atr(records[1][0]), ({"value": "a"}, 219))

    def test_serial_escape_length_and_assembly_timeout(self):
        decoder = SlipDecoder()
        self.assertEqual(list(decoder.feed(b"\xc0\xdb\x01\xc0", 0))[0][1], "invalid SLIP escape")
        self.assertEqual(list(decoder.feed(b"\xc0" + b"a" * 1035, 1))[0][1], "oversize ATR")
        decoder = SlipDecoder()
        self.assertEqual(list(decoder.feed(b"\xc0a", 2)), [])
        self.assertEqual(list(decoder.feed(b"b", 3))[0][1], "serial frame assembly timed out")
        self.assertEqual(read_atr(list(decoder.feed(slip_frame({}, 0), 4))[0][0]), ({}, 0))

    def test_strict_schema_and_duplicate_json_keys(self):
        for payload in (b'{"a":1,"a":2}', b'[]', b'{"a":NaN}', b'"\xff"'):
            with self.subTest(payload=payload), self.assertRaises(ProtocolError):
                decode(payload)
        heartbeat = {"v": 1, "type": "heartbeat", "device": "B", "session_id": new_id(), "counter": True}
        with self.assertRaises(ProtocolError):
            validate(heartbeat, "B", from_station=True)


class TcpCodecTests(unittest.IsolatedAsyncioTestCase):
    async def test_split_prefix_and_body_and_joined_records(self):
        reader = asyncio.StreamReader()
        first, second = tcp_frame({"n": 1}), tcp_frame({"n": 2})
        reader.feed_data(first[:1])
        task = asyncio.create_task(read_tcp(reader))
        await asyncio.sleep(0)
        reader.feed_data(first[1:6])
        await asyncio.sleep(0)
        reader.feed_data(first[6:] + second)
        self.assertEqual(await task, ({"n": 1}, first))
        self.assertEqual(await read_tcp(reader), ({"n": 2}, second))

    async def test_length_partial_eof_and_invalid_json(self):
        for raw, error in ((struct.pack(">I", 1025), ProtocolError),
                           (struct.pack(">I", 10) + b"{}", asyncio.IncompleteReadError),
                           (struct.pack(">I", 2) + b"{x", ProtocolError)):
            reader = asyncio.StreamReader()
            reader.feed_data(raw)
            reader.feed_eof()
            with self.assertRaises(error):
                await read_tcp(reader)
