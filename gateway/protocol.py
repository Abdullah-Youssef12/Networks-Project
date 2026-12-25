"""Station message validation and the two production codecs."""

import asyncio
import binascii
import json
import re
import struct
import uuid

MAX_BODY = 1024
MAX_RECORD = MAX_BODY + 10
FRAME_TIMEOUT = 1.0
END, ESC, ESC_END, ESC_ESC = 0xC0, 0xDB, 0xDC, 0xDD
CONTROLS = {"config", "start", "pause", "resume", "stop"}
HEADER = {"v", "type", "device", "session_id"}
HEX_ID = re.compile(r"[0-9a-f]{32}\Z")
LIMITS = {
    "target": (1, 1000), "production_ms": (1, 60000), "inspection_ms": (1, 60000),
    "k": (-2**31, 2**31 - 1), "n": (1, 2**31 - 1),
}
# Operators choose the five settings above. The gateway adds where A starts counting:
# 1 for a new batch, later when it resumes one, target + 1 when every part is already made.
STATION_LIMITS = {**LIMITS, "first_part": (1, 1001)}
ERRORS = {"BAD_STATE", "ID_CONFLICT", "QUEUE_FULL", "BAD_CONFIG",
          "STALE_BATCH", "CANCELLED", "DEVICE_ERROR", "OUT_OF_ORDER"}


class ProtocolError(ValueError):
    pass


# Station management, inspector only. These carry no batch or command identity.
FROM_B = {"status": {"fw", "path", "ip", "rssi", "wake", "sensor_ok", "sleeps"},
          "sleep": {"reason", "wake_s"},
          "ota": {"state", "offset", "error"}}
TO_B = {"power": {"idle_s", "hold", "sensor"},
        "net": {"path", "url"},
        "ota_begin": {"size", "sha256"},
        "ota_end": set(),
        "ota_abort": set()}
MANAGEMENT = FROM_B.keys() | TO_B.keys()
PATHS = {"direct", "relay"}
SLEEP_REASONS = {"sensor", "network", "inactivity"}
WAKE_REASONS = {"boot", "timer", "button", "restart"}
OTA_STATES = {"ready", "writing", "verified", "failed"}


def _text(value, limit):
    return isinstance(value, str) and len(value) <= limit


def validate_management(obj, kind, device, from_station):
    table = FROM_B if from_station else TO_B
    if device != "B" or kind not in table:
        raise ProtocolError("management message sent in the wrong direction")
    exact_fields(obj, HEADER | table[kind])
    checks = {
        "status": lambda: (_text(obj["fw"], 32) and obj["path"] in PATHS and _text(obj["ip"], 45)
                           and integer(obj["rssi"], -127, 0) and obj["wake"] in WAKE_REASONS
                           and type(obj["sensor_ok"]) is bool and integer(obj["sleeps"], 0, 2**31)),
        "sleep": lambda: obj["reason"] in SLEEP_REASONS and integer(obj["wake_s"], 1, 3600),
        "ota": lambda: (obj["state"] in OTA_STATES and integer(obj["offset"], 0, 2**31)
                        and _text(obj["error"], 64)),
        "power": lambda: (integer(obj["idle_s"], 0, 3600) and type(obj["hold"]) is bool
                          and obj["sensor"] in {"keep", "fail", "clear"}),
        "net": lambda: obj["path"] in PATHS | {"keep"} and _text(obj["url"], 128),
        "ota_begin": lambda: integer(obj["size"], 1, 2**22) and _text(obj["sha256"], 64),
    }
    if kind in checks and not checks[kind]():
        raise ProtocolError(f"invalid {kind} message")


def new_id():
    return uuid.uuid4().hex


def is_id(value):
    return isinstance(value, str) and bool(HEX_ID.fullmatch(value))


def integer(value, low, high):
    return type(value) is int and low <= value <= high


def exact_fields(obj, expected):
    if type(obj) is not dict or obj.keys() != expected:
        raise ProtocolError("unexpected or missing fields")


def validate_settings(obj, keys=LIMITS.keys()):
    exact_fields(obj, keys)
    for key in keys:
        if not integer(obj[key], *STATION_LIMITS[key]):
            raise ProtocolError(f"{key} must be an integer in {STATION_LIMITS[key]}")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError(f"duplicate key: {key}")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ProtocolError(f"invalid JSON constant: {value}")


def decode(data):
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                         parse_constant=_invalid_constant)
    except (ValueError, RecursionError) as error:
        raise ProtocolError(str(error)) from error
    if type(obj) is not dict:
        raise ProtocolError("expected a JSON object")
    return obj


def encode(obj):
    data = json.dumps(obj, separators=(",", ":"), allow_nan=False).encode()
    if not 1 <= len(data) <= MAX_BODY:
        raise ProtocolError("JSON body length out of range")
    return data


def ref_fields(kind):
    if kind in CONTROLS:
        return {"cmd_id"}
    if kind == "inspect":
        return {"job_id", "part_id"}
    if kind == "part":
        return {"part_id"}
    raise ProtocolError("unknown operation reference")


def correlation(message):
    kind = message.get("for_type", message["type"])
    return (message["batch_id"], kind,
            message.get("cmd_id") or message.get("job_id") or message.get("part_id"),
            message.get("part_id"))


def station_settings(device):
    return {"target", "production_ms", "first_part"} if device == "A" else {"inspection_ms", "k", "n"}


def validate(obj, device, from_station):
    kind = obj.get("type")
    if not isinstance(kind, str):
        raise ProtocolError("invalid message type")
    if not integer(obj.get("v"), 1, 1) or obj.get("device") != device or not is_id(obj.get("session_id")):
        raise ProtocolError("invalid envelope")
    if kind == "hello":
        exact_fields(obj, HEADER | ({"boot_id"} if from_station else set()))
        if from_station and not is_id(obj["boot_id"]):
            raise ProtocolError("invalid boot ID")
        return
    if kind == "heartbeat":
        exact_fields(obj, HEADER | {"counter"})
        if not integer(obj["counter"], 0, 2**32 - 1):
            raise ProtocolError("invalid heartbeat counter")
        return
    if kind in MANAGEMENT:
        validate_management(obj, kind, device, from_station)
        return

    if not is_id(obj.get("batch_id")):
        raise ProtocolError("invalid batch ID")
    reference = obj.get("for_type") if kind in {"ack", "done"} else kind
    if not isinstance(reference, str):
        raise ProtocolError("invalid operation reference")
    identity = ref_fields(reference)
    allowed = {"config", "stop"} | ({"start", "pause", "resume"} if device == "A" else {"inspect"})
    if device == "A":
        allowed.add("part")
    station_origin = (kind == "part" or
                      (kind in {"ack", "done"} and reference != "part"))
    if reference not in allowed or from_station != station_origin:
        raise ProtocolError("message sent in the wrong direction")
    fields = HEADER | {"batch_id"} | identity
    if kind in {"ack", "done"}:
        fields |= {"for_type", "error"} | ({"stage"} if kind == "ack" else {"result"})
    elif kind == "config":
        fields |= station_settings(device)
    exact_fields(obj, fields)
    for key in identity:
        valid = integer(obj[key], 1, 1000) if key == "part_id" else is_id(obj[key])
        if not valid:
            raise ProtocolError(f"invalid {key}")
    if kind == "config":
        validate_settings({key: obj[key] for key in station_settings(device)}, station_settings(device))
    elif kind == "ack":
        if obj["stage"] not in ("delivered", "accepted", "rejected"):
            raise ProtocolError("invalid ACK stage")
        error = obj["error"]
        if obj["stage"] == "rejected":
            validate_error(error)
        elif error is not None:
            raise ProtocolError("successful ACK contains an error")
    elif kind == "done":
        if reference == "part":
            raise ProtocolError("part notifications are settled by ACK")
        result, error = obj["result"], obj["error"]
        if error is not None:
            validate_error(error)
            if result is not None:
                raise ProtocolError("failed operation contains a result")
        elif reference == "inspect":
            exact_fields(result, {"verdict"})
            if result["verdict"] not in ("PASS", "FAIL"):
                raise ProtocolError("invalid verdict")
        elif reference == "config":
            validate_settings(result, station_settings(device))
        else:
            exact_fields(result, {"ok"})
            if result["ok"] is not True:
                raise ProtocolError("invalid control result")


def validate_error(error):
    exact_fields(error, {"code"})
    if not isinstance(error["code"], str) or error["code"] not in ERRORS:
        raise ProtocolError("unknown station error code")


def reply(request, kind, **fields):
    operation = request["type"]
    keys = (HEADER - {"type"}) | {"batch_id"} | ref_fields(operation)
    return {**{key: request[key] for key in sorted(keys)}, "type": kind,
            "for_type": operation, **fields}


def tcp_frame(obj):
    body = encode(obj)
    return struct.pack(">I", len(body)) + body


async def read_tcp(reader):
    body, raw = await read_frame(reader)
    if len(body) in (26, 74, 138) and not body.startswith(b"{"):
        return body, raw
    return decode(body), raw


async def read_frame(reader, limit=MAX_BODY):
    first = await reader.readexactly(1)
    async with asyncio.timeout(FRAME_TIMEOUT):
        prefix = first + await reader.readexactly(3)
        length, = struct.unpack(">I", prefix)
        if not 1 <= length <= limit:
            raise ProtocolError("TCP length out of range")
        body = await reader.readexactly(length)
    return body, prefix + body


def crc(data):
    return binascii.crc_hqx(data, 0xFFFF)


def slip_frame(obj, seq):
    payload = encode(obj)
    record = struct.pack(">HIH", 0, seq, len(payload)) + payload
    record += struct.pack(">H", crc(record))
    escaped = record.replace(b"\xdb", b"\xdb\xdd").replace(b"\xc0", b"\xdb\xdc")
    return b"\xc0" + escaped + b"\xc0"


def read_atr(record):
    if len(record) < 11:
        raise ProtocolError("short ATR")
    test_id, seq, count = struct.unpack_from(">HIH", record)
    if test_id != 0 or len(record) != 10 + count or not 1 <= count <= MAX_BODY:
        raise ProtocolError("invalid ATR header or length")
    if crc(record[:-2]) != int.from_bytes(record[-2:], "big"):
        raise ProtocolError("bad ATR CRC")
    return decode(record[8:-2]), seq


class SlipDecoder:
    """Assemble bounded frames and discard malformed bytes through the next END."""

    def __init__(self):
        self.buffer = bytearray()
        self.started = None
        self.escaped = False
        self.discard = False
        self.synced = False

    def feed(self, data, now):
        if self.started is not None and now - self.started >= FRAME_TIMEOUT:
            self._invalidate()
            yield None, "serial frame assembly timed out"
        for byte in data:
            if byte == END:
                if self.escaped and not self.discard:
                    yield None, "truncated SLIP escape"
                elif self.buffer and not self.discard:
                    yield bytes(self.buffer), None
                self.buffer.clear()
                self.escaped = self.discard = False
                self.started = None
                self.synced = True
            elif self.synced and not self.discard:
                if self.started is None:
                    self.started = now
                if self.escaped:
                    self.escaped = False
                    if byte not in (ESC_END, ESC_ESC):
                        self._invalidate()
                        yield None, "invalid SLIP escape"
                        continue
                    byte = END if byte == ESC_END else ESC
                elif byte == ESC:
                    self.escaped = True
                    continue
                self.buffer.append(byte)
                if len(self.buffer) > MAX_RECORD:
                    self._invalidate()
                    yield None, "oversize ATR"

    def _invalidate(self):
        self.buffer.clear()
        self.started = None
        self.discard = True
