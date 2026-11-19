# Networks Abdullah

Personal MCT431 Milestone 1 gateway, operator console and simulated ESP32 bench.

## Run on Windows

Open PowerShell at the repository root.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m gateway --simulate
```

Open [the operator console](http://127.0.0.1:8080/). When both stations are online, press **Start** with the default settings. Expect 10 produced, **7 PASS and 3 FAIL**, with failures on 2, 5 and 8. The simulator uses the SLIP/ATR codec over a duplex in-memory stream and the actual TCP listener with a loopback inspection client. If 8080 is occupied, add `--http-port 8081` and use that port in the browser.

For hardware mode, replace `COM4` with A's actual USB port and have B connect to the gateway's LAN address on TCP 9000.

```powershell
.\.venv\Scripts\python.exe -m serial.tools.list_ports
.\.venv\Scripts\python.exe -m gateway --serial-port COM4
```

Use a private 2.4 GHz hotspot or isolated router. If needed, allow inbound TCP 8080 and 9000 on that network. From the operator laptop, browse to `http://<gateway-ip>:8080/`. The application uses local assets and links. Physical integration and an offline cold start remain to be verified with the boards and second laptop.

## System

```mermaid
flowchart LR
    A["ESP32 A · production"] <-->|"USB serial · SLIP/ATR"| G["Laptop · gateway + queue"]
    B["ESP32 B · inspection"] <-->|"Wi-Fi · TCP 9000"| G
    O["Operator laptop"] <-->|"HTTP / WebSocket 8080"| G
```

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Running: Both configs and A Start complete
    Running --> Paused: A confirms Pause
    Paused --> Running: A confirms Resume
    Running --> Idle: Batch complete or Stop
    Paused --> Idle: Batch complete or Stop
    Idle --> Fault: Setup fails after Start
    Running --> Fault: Overflow, deadline or link failure
    Paused --> Fault: Deadline or link failure
    Fault --> Idle: Stop and fresh healthy sessions
```

The gateway owns identifiers, queue and counts. A produces parts and B computes verdicts. The FIFO has four waiting slots alongside one active inspection. The next unique part arriving at a full FIFO raises Fault and is recorded as overflow.

SLIP and CRC make the USB byte stream independently verifiable. TCP preserves byte order, the length prefix restores message boundaries, and application ACKs separate receipt from work. HTTP submits controls and WebSocket pushes live status.

## Verify and capture

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip install -r requirements-evidence.txt
.\.venv\Scripts\python.exe -m tools.capture_demo
```

The capture command starts its own loopback gateway and requires Wireshark with Npcap. Stop any other gateway using those ports first, or select a different HTTP port with `--http-port`. See the [firmware handoff](docs/protocol.md) and [verification runbook](docs/verification.md). Local `artifacts/` holds the logs and captures. Formal benchmarking belongs to Milestone 2.
