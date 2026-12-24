"""Give the inspection station the current relay address over its USB cable.

Needed only when the station is already on the second network and the tunnel
address has changed, so it cannot be reached to be told.

    python -m tools.push_relay COM8 --state http://192.168.1.8:8080/api/state
"""

import argparse
import json
import time
import urllib.request

import serial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", help="USB port of the inspection station")
    parser.add_argument("--state", default="http://127.0.0.1:8080/api/state",
                        help="the gateway's /api/state, at its --host address")
    args = parser.parse_args()
    with urllib.request.urlopen(args.state, timeout=3) as response:
        url = json.load(response)["station"]["relay_url"]
    if not url:
        raise SystemExit("No relay address yet. Start the gateway with --relay.")
    link = serial.Serial()
    link.port, link.baudrate, link.timeout = args.port, 115200, 0.3
    link.dtr = link.rts = False  # opening the port must not reset the board
    link.open()
    try:
        deadline = time.monotonic() + 90  # the board may be asleep between retries
        while time.monotonic() < deadline:
            link.write(f"relay {url}\n".encode())
            end = time.monotonic() + 2
            while time.monotonic() < end:
                line = link.readline().decode("utf-8", "replace").strip()
                if line == "Saved a new relay address" or line == "Relay address unchanged":
                    print("The station saved", url)
                    return
    finally:
        link.close()
    raise SystemExit("The station did not answer on this port.")


if __name__ == "__main__":
    main()
