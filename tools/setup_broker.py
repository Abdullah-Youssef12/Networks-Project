"""Generate a private Mosquitto configuration and board settings for this LAN."""
import getpass
import ipaddress
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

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
passwords = local / "passwords"
passwords.write_text("".join(f"{user}:{password}\n" for user, password in users.items()))
subprocess.run([str(Path(os.environ["ProgramFiles"]) / "mosquitto/mosquitto_passwd.exe"),
                "-U", "passwords"], cwd=local, check=True)
(local / "acl").write_text("""user gateway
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
(local / "broker.conf").write_text(f"""allow_anonymous false
password_file passwords
acl_file acl
log_dest file broker.log
log_type all
listener 1883 {host}
protocol mqtt
listener 9002 {host}
protocol websockets
""")
values = dict(HOME_SSID=ssid, HOME_PASSWORD=wifi, HOME_IP=host, BROKER_PASSWORD=users["esp"])
(root / "firmware/inspection/local.h").write_text("#pragma once\n" + "".join(
    f"#define {key} {json.dumps(value)}\n" for key, value in values.items()))
