# Networks Abdullah

## Dashboard and project bonus

The gateway serves a 3D digital twin of the line at `/`, with the earlier dashboard at `/classic`. See the [bonus and twin guide](docs/bonus.md) for setup, the demonstration steps and limits.

## Milestone 2

See the [physical setup, authenticated MQTT, benchmark matrix and demo guide](docs/milestone-2.md). The new console supports both Production and Benchmarking. The original production-only setup follows.

MCT431 Milestone 1 production and inspection system. This repository includes the gateway, lightweight operator console, both ESP32 firmware projects, and the simulator and verification tools.

## Run on Windows

Open PowerShell at the repository root.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m gateway --simulate
```

Open [the operator console](http://127.0.0.1:8080/). When both stations are online, press **Start** with the default settings. Expect 10 produced, **7 PASS and 3 FAIL**, with failures on 2, 5 and 8. The simulator uses the SLIP/ATR codec over a duplex in-memory stream and the actual TCP listener with a loopback inspection client. If 8080 is occupied, add `--http-port 8081` and use that port in the browser.

## Run with the physical ESP32s

Build and flash A (production) and B (inspection) with the [firmware setup and verification runbook](docs/verification.md). B joins the local Wi-Fi and initiates the TCP connection to the gateway on port 9000. Use A's actual COM port and bind the server to the gateway's Wi-Fi address.

```powershell
.\.venv\Scripts\python.exe -m serial.tools.list_ports
.\.venv\Scripts\python.exe -m gateway --serial-port COM8 --host <gateway-wifi-ip>
```

Use a private 2.4 GHz hotspot or isolated router. If needed, allow inbound TCP 8080 and 9000 on that network. From the operator laptop on the same network, browse to `http://<gateway-wifi-ip>:8080/`. **Job 002 · Part 2** is the display label. Expand **Full job ID** in the console to get the original ID for Wireshark.

The physical acceptance run passed all 15 checks, including a Start command and completed WebSocket snapshot on a separate laptop. The default settings produced **7 PASS / 3 FAIL**, and the changed rule produced **8 PASS / 2 FAIL** without reflashing. The upstream-disconnected cold start was outside that run. See the [measured results](docs/verification.md#physical-acceptance-results).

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
    Fault --> Running: Lost station returns, batch resumes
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
