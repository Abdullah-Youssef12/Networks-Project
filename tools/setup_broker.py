"""Generate a private Mosquitto configuration and board settings for this LAN."""
import getpass
import ipaddress
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

from gateway.secure import load_key

root = Path(__file__).resolve().parents[1]
local = root / ".local"
local.mkdir(exist_ok=True)
host = str(ipaddress.IPv4Address(sys.argv[1]))
ssid = sys.argv[2]
wifi = getpass.getpass("2.4 GHz password: ") if sys.stdin.isatty() else input()
if not 8 <= len(wifi) <= 63 or not 1 <= len(ssid.encode()) <= 32:
    raise ValueError("Invalid network settings")
accounts = local / "accounts.json"
if not accounts.exists():
    accounts.write_text(json.dumps({name: secrets.token_urlsafe(22)
                                    for name in ("gateway", "esp", "operator", "restricted")}, indent=2))
users = json.loads(accounts.read_text())
if "relay_b" not in users:
    users["relay_b"] = secrets.token_urlsafe(22)
    accounts.write_text(json.dumps(users, indent=2))
link_key = load_key(local / "link.key", create=True)
passwords = local / "passwords"
passwords.write_text("".join(f"{user}:{password}\n" for user, password in users.items() if user != "relay_b"))
subprocess.run([str(Path(os.environ["ProgramFiles"]) / "mosquitto/mosquitto_passwd.exe"),
                "-U", "passwords"], cwd=local, check=True)
relay = local / "relay_passwords"
relay.write_text(f"relay_b:{users['relay_b']}\n")
subprocess.run([str(Path(os.environ["ProgramFiles"]) / "mosquitto/mosquitto_passwd.exe"),
                "-U", "relay_passwords"], cwd=local, check=True)
(local / "relay_acl").write_text("""user relay_b
topic write mct431/relay/up
topic read mct431/relay/down
""")
(local / "acl").write_text("""user gateway
topic read mct431/relay/up
topic write mct431/relay/down
topic read mct431/operator/command
topic write mct431/operator/status
topic write mct431/operator/ack
topic write mct431/benchmark/request
topic read mct431/benchmark/response
topic write mct431/inspection/request
topic read mct431/inspection/result
user esp
topic read mct431/benchmark/request
topic write mct431/benchmark/response
topic read mct431/inspection/request
topic write mct431/inspection/result
user operator
topic write mct431/operator/command
topic read mct431/operator/status
topic read mct431/operator/ack
user restricted
topic read mct431/operator/status
""")
# Per-listener settings keep the internet-facing relay listener to its one account.
lan = "allow_anonymous false\npassword_file passwords\nacl_file acl\n"
(local / "broker.conf").write_text(f"""per_listener_settings true
log_dest file broker.log
log_type all
listener 1883 {host}
protocol mqtt
{lan}listener 9002 {host}
protocol websockets
{lan}listener 9003 127.0.0.1
protocol websockets
allow_anonymous false
password_file relay_passwords
acl_file relay_acl
""")
values = dict(HOME_SSID=ssid, HOME_PASSWORD=wifi, HOME_IP=host, BROKER_PASSWORD=users["esp"],
              RELAY_PASSWORD=users["relay_b"], LINK_KEY=link_key.hex())
(root / "firmware/inspection/local.h").write_text("#pragma once\n" + "".join(
    f"#define {key} {json.dumps(value)}\n" for key, value in values.items()))
