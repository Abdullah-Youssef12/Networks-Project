# Milestone 2 · physical setup and demonstration

## Hardware and setup

The gateway uses one Windows PC, an ESP32 A connected over USB and ESP32 B connected over 2.4 GHz Wi-Fi. For the demo the second PC opens the operator page on the same LAN. Bench tests need no second PC. Use a trusted lab LAN, since MQTT password authentication on these ports uses plaintext transport.

1. From the repository root, create the Python 3.12 environment described in the README. Run the following commands in PowerShell. Install PlatformIO, Node.js, Wireshark with Npcap and Mosquitto with WebSockets support. The operator uses a locally served Paho browser client. The browser and broker require no cloud service.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-evidence.txt playwright
npm.cmd install --prefix .local --ignore-scripts --no-audit --no-fund paho-mqtt@1.1.0
.\.venv\Scripts\python.exe -m serial.tools.list_ports -v
Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias Wi-Fi
& 'C:\Program Files\Wireshark\dumpcap.exe' -D
```

2. Confirm station roles before uploading. Production answers a SLIP hello, and inspection prints “Inspection station booted” at 115200 baud. Save both full flash images privately with esptool. On the December bench A was COM8 and B was COM9. The Vodafone laptop address was 192.168.1.8 and B obtained 192.168.1.174 by DHCP. Use the laptop's actual address below.
3. Keep the existing ignored hotspot header from Milestone 1. On a fresh checkout create it from firmware/inspection/secrets.example.h with the iPhone credentials and gateway address. On Vodafone run the setup below. The setup generates the ignored primary header, separate random accounts in .local/accounts.json, a hashed password file, topic ACLs and broker configuration. Existing account passwords persist. Store rollback images and local configuration privately.

```powershell
.\.venv\Scripts\python.exe -m tools.setup_broker 192.168.1.8 Vodafone_VDSL_2F2E_2.4G
pio run
pio run -e production -t upload --upload-port COM8
pio run -e inspection -t upload --upload-port COM9
```

4. Start the lab broker in a separate terminal. The listener binds only to the supplied LAN address. The default loopback-only Windows service may coexist. Verify inbound TCP 1883, 9000, 8080 and 9002 from the test LAN. The laptop initiates UDP 9001 and Modbus TCP 502 to B. Recreate settings and restart the broker when addresses change. B alternates networks on 12-second join failures. Each profile carries its own gateway address. For the iPhone demo bind the broker and gateway to the hotspot laptop address.

```powershell
Set-Location .local
& 'C:\Program Files\mosquitto\mosquitto.exe' -c broker.conf
```

5. Start one gateway at a time. For the interactive hardware console run the first command. To execute the automatic matrix stop the interactive gateway first, then run the second command with the current Wi-Fi capture interface. It starts its own gateway and exits after the matrix. For a restart supply --resume followed by the printed 32-character suite ID. The runner skips completed JSON checkpoints. Keep the laptop awake and both USB cables connected.

```powershell
.\.venv\Scripts\python.exe -m gateway --serial-port COM8 --host 192.168.1.8 --mqtt
.\.venv\Scripts\python.exe -m tools.run_matrix --host 192.168.1.8 --interface '\Device\NPF_{E19EB518-846C-441F-8C52-006FDEE47CEE}'
```

6. Open http://192.168.1.8:8080/ on either PC. Verify both heartbeat rows. In Production run the default batch and verify 7 accepted, 3 rejected. Change the rule and timings, then check Pause, Resume and Stop. Select MQTT, enter the operator password from the private account file and wait for MQTT connected. Demonstrate the same command stages and results over MQTT. Run the security check while idle. Switch to Benchmarking, select a single case or the full matrix. Single runs use 500 records. Export CSV after the first checkpoint. Return to Production when the suite ends.

```powershell
.\.venv\Scripts\python.exe -m tools.check_mqtt --host 192.168.1.8
.\.venv\Scripts\python.exe -m unittest discover -s tests
.\.venv\Scripts\python.exe -m tools.analyze_matrix artifacts/physical/<suite-id> --captures
.\.venv\Scripts\python.exe -m tools.annotate_matrix artifacts/physical/<suite-id>
```

With --simulate the benchmark uses a software echo for development. Only the physical suite contributes to the comparison. The full capture contains local credentials. Keep private.pcapng, all firmware binaries, .local and both secrets headers private. Use the filtered stations.pcapng and its frame index for sharing. The index uses new frame numbers after filtering. USB bytes and decoded records are in serial.jsonl and the per-run CSV.

## Architecture

```mermaid
flowchart LR
  A[ESP32 A] <-->|USB SLIP| G[Gateway and benchmark harness]
  B[ESP32 B] <-->|TCP 9000, UDP 9001, Modbus 502| G
  B <-->|MQTT 1883| M[Mosquitto on laptop]
  G <-->|MQTT 1883| M
  O[Operator browser] <-->|HTTP and WebSocket 8080| G
  O <-->|MQTT over WS 9002| M
```

```mermaid
stateDiagram-v2
  [*] --> Idle
  Idle --> Running: Start
  Running --> Paused: Pause
  Paused --> Running: Resume
  Running --> Idle: All inspected or Stop
  Paused --> Idle: Stop
  Running --> Fault: Overflow, timeout or disconnect
  Paused --> Fault: Link loss
  Fault --> Running: Station back, batch resumes
  Fault --> Paused: Station back, was paused
  Fault --> Idle: Stop and fresh sessions
  Idle --> BenchmarkReady: Select Benchmarking
  BenchmarkReady --> Measuring: Run
  Measuring --> BenchmarkReady: Complete or failed test
  BenchmarkReady --> Idle: Select Production
```

## Wire agreement

Production retains the Milestone 1 contract in protocol.md. Binary tests use nonzero test IDs. Each binary record has a big-endian 16-bit test ID, 32-bit sequence, 16-bit payload length, 16/64/128 payload bytes and a 16-bit CRC-16/CCITT-FALSE over header and payload. Byte i equals (seq+i) modulo 256. Sequence starts at zero. A and B validate both CRC and deterministic bytes before echoing. The gateway compares the entire returned record to regenerated bytes.

| Transport | Record boundaries and completion |
| --- | --- |
| USB | SLIP END and escaping as in production, with test ID zero reserved for production |
| TCP | Four-byte big-endian length followed by ATR. The production JSON and test records share the socket. |
| UDP | One ATR per datagram, port 9001 |
| MQTT | Binary ATR request and application response at matching QoS. The gateway records PUBACK timing separately for QoS 1. |
| Modbus TCP | Unit 1, FC16 write, FC03 read of matching completion and response. RTT includes both transactions. |

### Register map

Addresses are zero-based 16-bit holding registers. The MBAP transaction ID increments per request. The write is atomic and B makes a fresh response available synchronously. The client validates transaction, unit, operation, completion sequence, test ID and ATR. It polls again on a stale completion until the one-second deadline.

| Address | Contents |
| --- | --- |
| 0 | Trigger 1 in the same FC16 write as the request |
| 1 | Test ID |
| 2–3 | Sequence, high word first |
| 4 | Payload size in bytes |
| 5 onward | Packed payload followed by CRC, last possible register 69 |
| 100 | Application acceptance, 1 for valid |
| 101 | Error, 1 for invalid ATR |
| 102–103 | Completion sequence |
| 104–172 | Response ATR including its own header and CRC |

### MQTT topics and REST

All topics use the mct431/ prefix. Anonymous connections are disabled. The restricted user may read status only. The operator publishes operator/command at QoS 1 with the same JSON as POST /api/commands and receives operator/ack stages and operator/status snapshots. The gateway subscribes to commands, validates operation, identifiers, exact fields, bounds and current state, then dispatches through the common controller. Invalid messages produce mqtt_rejected events or application rejections. Broker denials appear in broker.log. ESP32 B subscribes to benchmark/request and publishes benchmark/response. The inspection/request and inspection/result topics are reserved for a possible production migration.

POST /api/benchmark accepts gateway_id and action production, benchmark, single or matrix. A single run also takes protocol (serial, tcp, udp, mqtt0, mqtt1, modbus), size, rate and kind (normal or fault). The optional resume ID must match the original case list. GET /api/state and /ws include mode and benchmark progress. GET /benchmark.csv exports completed rows.

## Measurement interpretation

Each of 6 configurations × 3 sizes × 2 rates × 3 repetitions runs once normally and once with controlled faults. The gateway schedules records using its monotonic clock. Nominal period is 100 or 20 ms. The 1 s deadline applies to each sequence. Distinct on-time valid responses determine success and payload goodput. Report mean, median, nearest-rank P95, population standard deviation and mean absolute consecutive RTT difference. The achieved rate uses the interval between the first and last scheduled dispatch. Modbus pipelines ordered FC16/FC03 pairs. RTT includes dispatch, both responses and any stale-read polling. The raw trace retains each sequence and its error.

Fault runs omit sequence 40, duplicate 80, change a payload byte after CRC at 120, defer gateway delivery of reply 160 by 1.15 s and interrupt the channel before 240. Receiver rejection can appear as missing, while the input fault column identifies injected corruption. Recovery starts at interruption and ends with the first matching valid on-time reply after reconnect. Serial and TCP reconnect to the board, MQTT reconnects the gateway client, UDP and Modbus reopen sockets after 250 ms. Recovery intervals therefore describe these specific interventions.

## Production protocol decision

Retain custom TCP for B. Across 18 normal runs each, the one-second success rates were 84.81% for TCP, 77.83% for Modbus TCP and 53.76% for MQTT QoS 1. Mean run P95 among timely responses was 233.67, 489.31 and 435.63 ms respectively. TCP also delivered the highest mean payload goodput among these three (1,787 B/s). It already carries the exact job identifier through both application acknowledgments and the verdict. The production regression exercises replay, expiry and duplicate suppression. TCP reconnect was slower in the induced interruption trials (median 2.18 s versus 0.27 s for Modbus and 0.06 s for QoS 1). The interventions differ by protocol. These observations apply to this LAN and firmware. Intermittent wireless stalls make the one-second reliability figures unsuitable as guarantees.

Keep USB for production part notifications. It returned 9,000 of 9,000 normal replies on time. UDP is suitable for replaceable cumulative counts with sequence checks (99.50% on time), while individual part notifications need the existing reliable admission mechanism. Use WebSocket for the browser's live view and MQTT snapshots for subscribers. Authenticated MQTT commands still need the application stages and stable identifiers. Broker PUBACK alone cannot prove completion.

Run the operator verification on an idle physical gateway with --mqtt. It uses Edge, sends actual Start/Pause/Resume/Stop commands and a second 10-part batch, then performs a separate 64-byte 10 Hz MQTT QoS 0 fault check. Choose a fresh output folder each time.

```powershell
.\.venv\Scripts\python.exe -m tools.verify_operator --host 192.168.1.8 --run-dir artifacts/operator-new
```

For isolated fault injections, stop the interactive gateway before running the following command.

```powershell
.\.venv\Scripts\python.exe -m tools.isolated_faults --host 192.168.1.8
```
