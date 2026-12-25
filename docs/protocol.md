# Milestone 1 firmware handoff

## Framing

A uses USB serial **115200, 8N1** with flow control disabled. The ATR is big-endian `test_id:u16 = 0`, `seq:u32`, `payload_len:u16`, UTF-8 JSON (1–1024 bytes) and `crc16:u16`. Start sequence at zero per connection or firmware boot and increment for each transmission including retries. Wrap modulo 2³². CRC-16/CCITT-FALSE covers header and payload (polynomial `0x1021`, initial `0xFFFF`, no reflection, final XOR zero). ASCII `123456789` gives `0x29B1`.

SLIP encloses the ATR in `C0` bytes and escapes interior `C0` as `DB DC` and `DB` as `DB DD`. Ignore empty frames. Discard invalid frames and resynchronize on the next END. The assembly deadline is 1000 ms from the first content byte. Codec fixture for `{}` at sequence zero: `c0 00 00 00 00 00 00 00 02 7b 7d f4 db dc c0`.

B initiates TCP to port **9000**. Prepend every JSON body with its four-byte big-endian length (1–1024). The assembly deadline is 1000 ms from the first prefix byte. Handle fragmented and coalesced records. Close the connection on invalid lengths, invalid JSON, incomplete EOF or assembly timeout. Discard well-framed messages with invalid application fields and record the reason.

## Exact fields

Every station message has `v:1`, `type`, `device:"A"|"B"` and `session_id`. All ID strings are 32 lowercase hex characters. A station creates a fresh `boot_id` each boot. Every listed key is required, and additional keys are rejected.

| Type | Direction | Additional fields |
| --- | --- | --- |
| `hello` | Gateway → station | None |
| `hello` | Station → gateway | `boot_id` |
| `heartbeat` | Both | `counter` (unsigned 32-bit, increases from 0 per sender/session) |
| `config` | Gateway → A | `batch_id`, `cmd_id`, `target`, `production_ms`, `first_part` |
| `config` | Gateway → B | `batch_id`, `cmd_id`, `inspection_ms`, `k`, `n` |
| `start`, `pause`, `resume` | Gateway → A | `batch_id`, `cmd_id` |
| `stop` | Gateway → A and B | `batch_id`, `cmd_id` (the same ID on both links) |
| `part` | A → gateway | `batch_id`, `part_id` |
| `inspect` | Gateway → B | `batch_id`, `job_id`, `part_id` |
| `ack` | Receiver → sender | `batch_id`, original identity fields, `for_type`, `stage`, `error` |
| `done` | Station → gateway | `batch_id`, original identity fields, `for_type`, `result`, `error` |

The identity field for a control is `cmd_id`, for inspection it is `job_id` and `part_id`, and for a part notification it is `part_id`. Echo the original operation in `for_type`. Send separate `delivered` and `accepted` ACKs, or `delivered` and `rejected`. Set `error` null unless rejected. Each accepted command/job completes with `done`. Config returns the exact applied settings, inspection returns `{"verdict":"PASS"}` or `{"verdict":"FAIL"}`, and other controls return `{"ok":true}`. Success has null error. Failure has null result. The error object has one `code` from `BAD_STATE`, `ID_CONFLICT`, `QUEUE_FULL`, `BAD_CONFIG`, `STALE_BATCH`, `CANCELLED`, `DEVICE_ERROR` and `OUT_OF_ORDER`. Part notifications settle with ACK.

Settings are integers with target 1–1000, both times 1–60000 ms, signed 32-bit `k` and `n` 1–2147483647. A's sequential part IDs start at 1 for each batch. B computes FAIL if `(part_id + k) mod n == 0`. Use signed 64-bit arithmetic for the sum.

### Example inspection request, delivery and completion

```json
{"v":1,"type":"inspect","device":"B","session_id":"11111111111111111111111111111111","batch_id":"22222222222222222222222222222222","job_id":"33333333333333333333333333333333","part_id":2}
{"v":1,"type":"ack","device":"B","session_id":"11111111111111111111111111111111","batch_id":"22222222222222222222222222222222","job_id":"33333333333333333333333333333333","part_id":2,"for_type":"inspect","stage":"delivered","error":null}
{"v":1,"type":"ack","device":"B","session_id":"11111111111111111111111111111111","batch_id":"22222222222222222222222222222222","job_id":"33333333333333333333333333333333","part_id":2,"for_type":"inspect","stage":"accepted","error":null}
{"v":1,"type":"done","device":"B","session_id":"11111111111111111111111111111111","batch_id":"22222222222222222222222222222222","job_id":"33333333333333333333333333333333","part_id":2,"for_type":"inspect","result":{"verdict":"FAIL"},"error":null}
```

Each row is its own length-prefixed TCP record.

## Reliability and state

- The gateway sends hello once a second until answered. A new session cancels old station work and resets caches and counters. Echo the new session and boot ID. Same-session hello only replays hello. Ignore retired sessions. B reconnects after a TCP disconnect, then waits for a handshake.
- Send heartbeats every second after hello. Only an increasing counter for the current session refreshes liveness. Three seconds without a fresh heartbeat expires the session and stops local work. The gateway needs a fresh heartbeat before declaring a board ready. Start and Fault recovery renew both links.
- Keep a response history by command or job ID for the session. Replay known stages or results on exact retries without restarting timers. Reject changed content under the same ID. B rejects a second job ID for an already admitted part. Keep timers independent of link processing.
- Use at most three sends. Until accepted, retry at first send + 1000 ms and + 2000 ms with a 3000 ms acceptance deadline. After acceptance, use the remainder of the send budget in the window after the configured service time. Hard deadline is first send + service time + 3000 ms, with zero service time for controls. A matching completion before the applicable deadline may settle work despite missing ACKs. Log unobserved stages.
- A sends one pending `part` at a time and retries every second with the same batch and part ID, up to three total sends. A stops producing if it cannot settle that notification. While Running below target, the gateway faults if a new part is missing for production time + 3000 ms.
- A starts after config and Start. Pause gates new production and completes after any pending part notification settles. Resume continues the sequence and can release one elapsed timer. Gateway Pause gates inspection dispatch and lets the active job finish. During pending Start or Resume completion, an observed new part may be routed to B.
- Stop seals the batch at each station and cancels timers. Accept a matching-session Stop even if config never arrived. Gateway freezes accounting before sending Stop. Fault sends best-effort stops. If a station was lost or its sensor failed during a batch, the gateway holds the batch and, once both are healthy, sends new sessions, `config` (A with `first_part`, from 1 to target + 1) and `start`. Stop on a held batch renews the sessions and returns to Idle without waiting for them. Otherwise the batch ends and Idle needs operator Stop and two fresh healthy handshakes. Late and old-session replies never change counts.

## Operator interface

`POST /api/commands` with JSON `gateway_id` from live state, `cmd_id` and `action` (lowercase `start`, `pause`, `resume`, or `stop`). Start includes `settings` with the five validated settings. HTTP 202 means accepted for processing. Identical POST retries return the recorded stage. `GET /api/commands/{cmd_id}` returns status and `GET /api/state` returns the current snapshot.

`/ws` sends JSON `snapshot` and `event` objects. Snapshots include state, phase, readiness, device health, queue, batch/part state, command statuses and recent events. Events carry sequence, elapsed milliseconds, stage, relevant IDs and details. Reconnect receives a fresh snapshot immediately. The browser flags stale state after three seconds without snapshots.
