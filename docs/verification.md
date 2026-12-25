# Verification and Wireshark evidence

| Software checkpoint | Expected result |
| --- | --- |
| ATR, CRC and SLIP | Independent fixtures match. A corrupt frame is discarded and a subsequent valid part is admitted once. |
| TCP parsing | Split/coalesced records decode. Invalid lengths, incomplete records and invalid JSON fail closed. |
| Nominal batch | 10 distinct parts, 7 PASS and 3 FAIL. Failures are 2, 5 and 8. The queue stays shallow. |
| Operator stages and duplicate IDs | Separate delivered, accepted and completed events. Identical retries replay status. Conflicting payload returns 409. |
| Pause, Resume, Stop | Pause gates new work and lets the active inspection finish. Resume keeps the batch ID. Stop freezes counts. |
| Saturation | One active inspection and four waiting parts are allowed. The next unique part causes `QUEUE_FULL`. |
| Retry and liveness | Lost ACKs/results replay with the same ID and one simulated execution. Maximum three sends. Heartbeat replay does not extend liveness. |
| Link failure and stale replies | USB-style or TCP disconnect holds the batch, which resumes when both stations return. Old-session verdicts leave counts intact. |
| Resume after a fault | B lost, A lost, both lost, lost while Paused, after the last part, again during the resume, and a failed then repaired sensor each end with every part counted once. Stop ends a held batch. |

The capture script sends Start over HTTP and follows live WebSocket state. It verifies all ten job exchanges in a real Npcap loopback recording. Open `inspection.pcapng` in Wireshark. `frame-index.csv` and `annotation.md` identify request, delivery, acceptance and result frames. Match `job_id` across those files and `events.csv`. `serial.jsonl` holds the raw serial-style bytes and decoded SLIP/ATR frames. The queue plot uses seconds and waiting parts. The simulator computes verdicts in the B stand-in and labels the complete run as simulated.

## Build and connect the firmware

The two PlatformIO environments in the repository use the `esp32dev` target. The bench build resolved PlatformIO Core 6.1.19, Espressif 32 6.13.0, Arduino-ESP32 2.0.17 (package `3.20017.241212+sha.dcc1105b`), Xtensa GCC 8.4.0+2021r2-patch5, esptool 4.11.0 and ArduinoJson 7.4.2.

1. Connect Windows to the iPhone hotspot. Run `tools/Set-InspectionWifi.ps1` in PowerShell to enter the hotspot passphrase at a hidden prompt and write the ignored inspector header. For a manual setup, copy `firmware/inspection/secrets.example.h` to `firmware/inspection/secrets.h` and edit the local copy. Rebuild B if the active hotspot or gateway IP changes.
2. Run `pio run` before flashing. Confirm the devices and ports, and close any gateway or serial monitor holding COM8 or COM9. Run `pio run -e production -t upload --upload-port COM8`, then `pio run -e inspection -t upload --upload-port COM9`. The bench retained 4 MiB pre-flash rollback images under the ignored `artifacts/pre-flash` directory.
3. Launch the physical gateway with `python -m gateway --serial-port COM8 --host <gateway-wifi-ip>`. Board B uses COM9 for upload and diagnostics, and initiates the application connection over TCP 9000. Open `http://<gateway-wifi-ip>:8080/`.
4. For repeatable evidence, first run `python -m tools.hardware_verify --host 127.0.0.1 --http-port 8082 --tcp-port 9002 --serial-only`. This uses real A and a B stand-in. Then run `python -m tools.hardware_verify --host <gateway-wifi-ip> --interface <dumpcap-interface>` for two physical stations. Start the capture before B opens TCP. Release COM8 and the hardware listener ports before launching either verifier. Install Playwright in the gateway's Python environment and add `--browser` to drive installed Microsoft Edge and save screenshots. Add `--keep-open` to leave the gateway available after verification.

## Physical demonstration checklist

1. Review both ESP32s against the [wire contract](protocol.md). Check A over the actual COM port first. Use the decoded serial log to confirm framing, CRC, configuration and part retries.
2. Connect B over Wi-Fi to the gateway IP. Before B connects, start Wireshark on the gateway interface carrying that traffic. Use capture filter `tcp port 9000` and display filter `tcp.port == 9000`. Save `inspection.pcapng` alongside the run logs. [Wireshark capture options](https://www.wireshark.org/docs/wsug_html_chunked/ChCapCaptureOptions.html)
3. Use **Follow TCP Stream** to view the four-byte lengths and JSON. Annotate the frames for an inspect request, its delivered and accepted ACKs, and its matching verdict. Application JSON shows acceptance and completion. [Wireshark Follow TCP Stream](https://www.wireshark.org/docs/wsug_html_chunked/ChAdvFollowStreamSection.html)
4. Run the default batch and a second rule configuration. Run 20 parts at production 1000 ms and inspection 3000 ms to exercise the full queue. Also test faster inspection than production. Reconcile the terminal queue, produced count and completed counts.
5. Use the second laptop with the upstream Internet disconnected. Cold-start the gateway, operate all controls and exercise retries, disconnects and stale results. Keep the physical capture, USB log, event CSV and queue plot together with the source revision.

## Physical acceptance results

Both real ESP32s and the second laptop were verified on 19 November 2026. The default and runtime-change batches each produced and inspected ten unique parts.

| Target production / inspection | Rule | Verdicts | Median measured production / inspection |
| --- | --- | --- | --- |
| 1000 / 250 ms | K=1, N=3 | 7 PASS, 3 FAIL (2, 5, 8) | 1000.0 / 246.6 ms |
| 1500 / 600 ms | K=0, N=4 | 8 PASS, 2 FAIL (4, 8) | 1500.0 / 584.6 ms |

Production spacing came from the gateway's decoded serial receive timestamps. Inspection timing came from the accepted-to-done interval in the Wireshark capture. The 20-part overload test retained four waiting parts and faulted at the attempted fifth enqueue.

The acceptance run also passed Pause, Resume, Stop, identical Start deduplication, same-ID cached verdict recovery, the three-send timeout limit, heartbeat expiry, TCP disconnect/recovery and old-result rejection. Fault tests intentionally withheld completions or heartbeats at gateway ingress, closed B's real TCP socket, or presented a previous session's result. A second laptop sent a Start command and received the completed snapshot. The run folder contained the 15-check summary, two annotated captures, the decoded serial and controller logs, and console screenshots. Run the verifier to create machine-local captures and logs.
