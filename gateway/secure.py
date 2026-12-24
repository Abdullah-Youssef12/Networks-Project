"""AES-256-GCM envelope for the gateway <-> ESP32 B link.

Layout: 0xE1 | boot ID (16) | nonce (12) | ciphertext | tag (16).
The authenticated header also covers the sender's direction, so a message cannot
be reflected back. The boot ID is zero only on a gateway hello; everything else is
bound to the inspector's current boot, which rejects replays from an earlier one.
Benchmark ATR records are not wrapped, so Milestone 2 measurements stay comparable.
"""

import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .protocol import ProtocolError

MAGIC = 0xE1
OVERHEAD = 1 + 16 + 12 + 16
NO_BOOT = bytes(16)
FROM_GATEWAY, FROM_STATION = b"G", b"B"
KEY_FILE = Path(".local/link.key")


class Cipher:
    def __init__(self, key, sender):
        if len(key) != 32:
            raise ValueError("The link key must be 32 bytes")
        self.aead = AESGCM(key)
        self.sender = sender
        self.peer = FROM_STATION if sender == FROM_GATEWAY else FROM_GATEWAY

    def seal(self, plain, boot=NO_BOOT):
        nonce = os.urandom(12)
        head = bytes([MAGIC]) + boot
        return head + nonce + self.aead.encrypt(nonce, plain, b"mct431" + self.sender + head)

    def open(self, sealed):
        """Return (plaintext, boot ID) or raise ProtocolError."""
        if len(sealed) <= OVERHEAD or sealed[0] != MAGIC:
            raise ProtocolError("unencrypted or short production message")
        head, nonce, body = sealed[:17], sealed[17:29], sealed[29:]
        try:
            plain = self.aead.decrypt(nonce, body, b"mct431" + self.peer + head)
        except InvalidTag:
            raise ProtocolError("encrypted message failed authentication") from None
        return plain, head[1:]


def load_key(path=KEY_FILE, create=False):
    if not path.exists():
        if not create:
            raise FileNotFoundError(f"{path} is missing. Run tools.setup_broker first.")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32), encoding="ascii")
    return bytes.fromhex(path.read_text(encoding="ascii").strip())
