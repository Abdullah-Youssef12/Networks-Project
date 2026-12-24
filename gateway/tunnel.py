"""Publish the broker's loopback WebSocket listener through a Cloudflare quick tunnel."""

import asyncio
import os
import re
import shutil
from contextlib import suppress
from pathlib import Path

URL = re.compile(rb"https://([a-z0-9]+(?:-[a-z0-9]+)+\.trycloudflare\.com)")
PORT = 9003


def executable():
    found = shutil.which("cloudflared")
    if found:
        return found
    for root in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if root and (path := Path(root) / "cloudflared/cloudflared.exe").exists():
            return str(path)
    raise FileNotFoundError("cloudflared is not installed (winget install Cloudflare.cloudflared)")


class Tunnel:
    def __init__(self, changed, port=PORT):
        self.changed = changed
        self.port = port
        self.url = None
        self.process = None

    async def run(self):
        while True:
            self.process = await asyncio.create_subprocess_exec(
                executable(), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            try:
                while line := await self.process.stderr.readline():
                    if match := URL.search(line):
                        if not match[1].startswith(b"api."):
                            self.url = f"wss://{match[1].decode()}/mqtt"
                            self.changed(self.url)
            finally:
                await self.close()
            self.url = None
            self.changed(None)
            await asyncio.sleep(5)

    async def close(self):
        if self.process and self.process.returncode is None:
            with suppress(ProcessLookupError):
                self.process.terminate()
            await self.process.wait()
