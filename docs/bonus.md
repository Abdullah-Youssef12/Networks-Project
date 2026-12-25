# Project bonus

Five additions to the Milestone 2 system. Only the inspection board (ESP32 B) has new firmware. The production board (ESP32 A) is unchanged.

| Bonus | What was built |
| --- | --- |
| Deep sleep | Sensor failure, network drop and inactivity each put B into deep sleep, and it recovers |
| Two isolated networks | B on a second network, laptop on the main network, joined by Mosquitto and a Cloudflare tunnel |
| Encryption | AES-256-GCM on every production and management message between B and the gateway |
| OTA update | New firmware installed from the dashboard, verified, with automatic rollback |
| Dashboard | 3D digital twin with replay, prediction, two-network view and guided demo |

## Setup

Once:

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
winget install Cloudflare.cloudflared
```

Create the broker accounts, the link key and `firmware/inspection/local.h`. Use the laptop's LAN address and the 2.4 GHz network name. The command asks for the Wi-Fi password.

```powershell
.venv\Scripts\python.exe -m tools.setup_broker 192.168.1.8 "YOUR_2.4GHZ_SSID"
```

The network name given above is the **main network** (`local.h`). `firmware/inspection/secrets.h` holds the **second network**'s name and password. Then flash B.

**Check which board is on which port first.** Windows numbers the ports by USB socket, not by board, so moving a cable swaps them. `esptool.py --port COMx read_mac` identifies a board.

```powershell
pio run -e inspection -t upload --upload-port COM8
```

## Run

Start the lab broker from `.local`, in its own terminal:

```powershell
& "C:\Program Files\mosquitto\mosquitto.exe" -c broker.conf
```

Start the gateway, giving A's port and the laptop's LAN address. `--relay` needs both `--host` and internet access.

```powershell
.venv\Scripts\python.exe -m gateway --serial-port COM9 --host 192.168.1.8 --relay
```

Open `http://192.168.1.8:8080`.

The tunnel address changes every time the gateway starts. A board on the main network receives it automatically over the encrypted link. A board already on the second network cannot be reached, so send it over USB:

```powershell
.venv\Scripts\python.exe -m tools.push_relay COM8 --state http://192.168.1.8:8080/api/state
```

## Demonstration with one laptop

Keep the laptop on the main network. Turn on the second network (a phone hotspot with **Maximize Compatibility**) and keep that screen open. The **Guided demo** button walks through these steps.

The planned layout is the presenter's hotspot as the main network and a friend's hotspot as the second. As of 23 December 2026 the boards are still set to home Wi-Fi (main) and the iPhone hotspot (second). Changing this needs `setup_broker` with the new name and address, new `secrets.h` values and a reflash of B over USB.

1. **Line and dashboard.** Start a 10-part batch. Click a part to show its job ID and times.
2. **Encryption.** Press **Two networks** to see the wire bytes beside the decrypted text. In Wireshark, filter `tcp.port == 9000` and follow the stream: no job IDs or verdicts are readable. Compare with the Milestone 2 capture, where they are.
3. **Two networks.** In **Board B**, press "Second network". The **Two networks** view moves B across. Run another batch and show B's `172.20.10.x` address beside the laptop's.
4. **Sensor failure.** Press "Fail the sensor", or BOOT on the board. B reports it and sleeps. Press "Repair the sensor" (up to 15 s), or BOOT again.
5. **Inactivity.** Set "Sleep after idle" to 20. B sleeps; "Start batch" wakes it. Set it back to 120.
6. **Network drop.** Turn the second network off while B is on it. B retries, then sleeps 15, 30, then 60 s. Turn it on and B returns by itself.
7. **OTA.** Build the two demonstration images, then upload `.pio/build/inspection-next/firmware.bin` with the operator password from `.local/accounts.json`. Upload `inspection-bad` to show rollback: it takes about 90 s and the old version returns.

```powershell
pio run -e inspection-next -e inspection-bad
```

For a convincing OTA proof, power B from a phone charger instead of the laptop.

## How it works

**Encrypted message.** `0xE1 | B boot ID (16) | nonce (12) | ciphertext | tag (16)`. The sender's direction and the boot ID are authenticated. Altered messages, reflected messages and messages recorded in an earlier boot are rejected. Over TCP each envelope keeps the 4-byte length prefix. Over MQTT it is the whole payload, on `mct431/relay/up` and `mct431/relay/down`.

**Management messages** (inside the envelope): `power` (idle limit, hold, sensor request), `status`, `sleep`, `net` (path and tunnel address), `ota_begin`, `ota`, `ota_end`, `ota_abort`. Firmware chunks are `0xF1 | offset (4) | up to 4096 bytes`, also encrypted.

**Broker.** The listener the tunnel reaches (`127.0.0.1:9003`) accepts one account, which can only write the uplink topic and read the downlink topic.

**Sleep.**

| Trigger | B does | Returns |
| --- | --- | --- |
| Sensor failure | Reports, sleeps, checks in every 15 s | Repair on the dashboard, or BOOT |
| Network drop | Sleeps 15, 30, then 60 s | Automatically |
| Inactivity | Reports, sleeps, checks in every 15 s | Start batch or Wake |

A sensor failure during a batch raises Fault `SENSOR_FAILURE` and holds the batch.

### Resuming a batch

A lost station (`LINK_DISCONNECTED`, `HEARTBEAT_TIMEOUT`, `LINK_WRITE_FAILED`, `DEVICE_RESTARTED`) or a failed sensor during Running or Paused puts the line in Fault without ending the batch. Finished verdicts stay. When both boards are healthy again the gateway opens new sessions, sends both their settings and continues: A starts at the next part number (`first_part`), and the part B had not finished is inspected again under a new job ID. Old-session replies are still ignored. A line that was Paused returns to Paused. Stop ends a held batch at any time and returns to Idle at once, even while a station is away; Start stays disabled until both are healthy. A full queue, parts out of order, conflicting replies, and operation or production timeouts still end the batch. The batch is held in the gateway's memory, so restarting the gateway loses it.

**Network choice.** B saves a path only after it reaches the gateway there. When its saved path keeps failing, one attempt in four uses the other network.

**OTA.** Allowed only when the line is idle. B checks the size and SHA-256 before switching. The new image must reach the gateway within 90 s or the previous one returns.

## Evidence

Measured on the two physical boards on 23 December 2026:

- `tools.hardware_verify` with encryption: all 14 checks passed, including 10-part batches with 7 PASS / 3 FAIL and 8 PASS / 2 FAIL (`artifacts/bonus-verify`).
- That capture contains no readable `job_id`. The Milestone 2 capture contains it 121 times.
- Two networks: 10-part batch with B on the hotspot, 9 PASS / 1 FAIL, about 235 ms per reply against 16 to 31 ms on the LAN.
- Sleep: sensor failure (both paths, and during a batch), inactivity with wake by Start, and network drop with 15 / 30 / 60 s back-off.
- OTA: 1.0 to 1.1 in 18 s on the LAN; 68 s and 64 s through the tunnel; the bad image rolled back.

Automated tests: `python -m unittest discover -s tests`.

## Limits

- The sensor failure is simulated by a button. No sensor is wired.
- Quick tunnels have no uptime guarantee. Record a video of a working run before the demonstration.
- After a long outage B may be in a 60 s sleep, or trying the other network, so reconnecting can take a few minutes. The EN button resets it and reconnects at once. BOOT means "sensor failure".
- Deep-sleep current was not measured.
- TLS verifies the tunnel's certificate chain and name, but not its expiry date, because B has no clock. The AES layer is what protects the content end to end.
- Firmware images are not signed. Protection is the link key plus the operator password.
- The dashboard is plain HTTP on the LAN, so the operator password crosses the home network unencrypted.
- The USB link to A and the benchmark test records are not encrypted. Benchmarking needs B on the main network.
- To change the link key, delete `.local/link.key`, run `setup_broker` again and reflash B over USB.

## Digital twin dashboard

`/` now serves the 3D twin (source in `twin/`, built files in `operator/twin/`). The earlier dashboard stays at `/classic`. The laptop needs no Node or internet to run it. After editing `twin/src`, rebuild with `npm install` once, then `npm run build` inside `twin/`.

Data path: the gateway sends snapshots and events over `/ws`; `twin/src/live/store.ts` holds the latest one; `twin/src/model/line.ts` turns it into the line state; `twin/src/scene/` draws that state. Commands use the same HTTP and MQTT requests as the classic dashboard. Machine shapes are illustrative; values and movements come from the gateway.

Production (Milestone 1): the line, batch controls, and the "Parts and log" panel. Benchmarking (Milestone 2): the button in the header. Board B bonuses: the "Board B" panel. MQTT login: the "Commands" panel.

### Twin features

| Button | What it does |
| --- | --- |
| Two networks | Main and second network platforms joined by the tunnel, with the latest bytes on the wire beside the decrypted text |
| Guided demo | The seven demonstration steps above; a step ticks only when the gateway shows the evidence, and nothing is triggered automatically |
| Replay | Plays any finished batch of this gateway run, saves it to a file, or opens a saved one |
| Preview in 3D | Plays a simulation of the current settings, labelled as a prediction |

The prediction uses the cycle time, the inspection time plus 30 ms, a queue of 4 and the K/N rule. It does not model Wi-Fi delays, pauses or faults other than a full queue. On 23 December 2026 three batches on the boards matched it to within 0.1 s, all on home Wi-Fi. On the hotspot the same 10-part settings took 14.0 s against a predicted 10.8 s (7 pass, 3 fail, about 250 ms per reply).

Checks on the final build: `tools.hardware_verify` 14 of 14 (`artifacts/twin-final`), `tools.verify_operator` passed (`artifacts/twin-final-mqtt`), and `npm test` in `twin/`.
