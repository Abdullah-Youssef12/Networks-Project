// What the twin draws. The live view and replay both produce this shape.
import type {GatewayEvent, Settings, Snapshot, Verdict} from "../live/types";

export type Place = "queue" | "inspect" | "pass" | "fail";

export interface TwinPart { id: number; jobId: string | null; place: Place; slot: number; verdict: Verdict | null }

export interface Line {
  batchId: string | null; settings: Settings | null; outcome: string | null;
  state: string; fault: string | null;
  parts: TwinPart[]; produced: number; accepted: number; rejected: number; depth: number; capacity: number;
  a: {up: boolean};
  b: {up: boolean; asleep: "sensor" | "network" | "inactivity" | null; busy: boolean; path: "direct" | "relay" | null};
}

export const EMPTY_LINE: Line = {
  batchId: null, settings: null, outcome: null, state: "Idle", fault: null, parts: [],
  produced: 0, accepted: 0, rejected: 0, depth: 0, capacity: 4,
  a: {up: false}, b: {up: false, asleep: null, busy: false, path: null},
};

export function fromSnapshot(s: Snapshot): Line {
  const batch = s.batch;
  const waiting = s.queue.waiting_part_ids;
  const parts: TwinPart[] = [];
  for (const part of batch?.parts ?? []) {
    let place: Place | null = null;
    let slot = 0;
    if (part.verdict) place = part.verdict === "PASS" ? "pass" : "fail";
    else if (part.stage === "inspecting" && part.job_id === s.queue.active_job_id) place = "inspect";
    else if (part.stage === "interrupted") place = "inspect";  // waits under the inspector for B
    else if (part.stage === "waiting" && waiting.includes(part.part_id)) {
      place = "queue";
      slot = waiting.indexOf(part.part_id);
    }
    // Cancelled and overflowed parts are not on the line; the table still lists them.
    if (place) parts.push({id: part.part_id, jobId: part.job_id, place, slot, verdict: part.verdict});
  }
  return {
    batchId: batch?.batch_id ?? null, settings: batch?.settings ?? null, outcome: batch?.outcome ?? null,
    state: s.state, fault: s.fault, parts,
    produced: batch?.produced ?? 0, accepted: batch?.accepted ?? 0, rejected: batch?.rejected ?? 0,
    depth: s.queue.depth, capacity: s.queue.capacity,
    a: {up: s.devices.A.connected},
    b: {
      up: s.devices.B.connected, asleep: s.station.sleeping?.reason ?? null,
      busy: s.queue.active_job_id !== null && !batch?.suspended, path: s.devices.B.connected ? s.station.path : null,
    },
  };
}

/** Rebuild the line as it was at time `at` (gateway milliseconds) from recorded events. */
export function fromEvents(batchId: string, events: GatewayEvent[], at: number): Line {
  const waiting: number[] = [];
  const parts = new Map<number, TwinPart>();
  let settings: Partial<Settings> = {};
  let outcome: string | null = null;
  let state = "Idle";
  let fault: string | null = null;
  let asleep: Line["b"]["asleep"] = null;
  let produced = 0;
  for (const e of events) {
    if (e.at_ms > at) break;
    if (e.kind === "station_sleep") asleep = e.data.reason;
    if (e.kind === "station_awake") asleep = null;
    if (e.batch_id !== batchId) continue;
    const id = e.part_id;
    if (e.kind === "station_stage" && e.stage === "completed" && !e.job_id && e.data.result) {
      settings = {...settings, ...e.data.result};
    } else if (e.kind === "operator_stage" && e.stage === "completed") {
      state = e.data.result?.state ?? state;
    } else if (e.kind === "queue_changed" && id !== null) {
      if (e.device === "A") {
        produced = Math.max(produced, id);
        waiting.push(id);
        parts.set(id, {id, jobId: e.job_id, place: "queue", slot: 0, verdict: null});
      } else {
        const index = waiting.indexOf(id);
        if (index >= 0) waiting.splice(index, 1);
        const part = parts.get(id);
        if (part) part.place = "inspect";
      }
    } else if (e.kind === "part_stage" && e.stage === "rejected" && id !== null) {
      produced = Math.max(produced, id);
    } else if (e.kind === "verdict" && id !== null) {
      const verdict = e.data.verdict as Verdict;
      parts.set(id, {id, jobId: e.job_id, place: verdict === "PASS" ? "pass" : "fail", slot: 0, verdict});
    } else if (e.kind === "batch_resumed") {
      state = e.data.state;
      fault = null;
    } else if (e.kind === "batch_outcome") {
      outcome = e.data.outcome;
      state = outcome === "FAULTED" ? "Fault" : "Idle";
      // Fencing a batch cancels what is still being inspected.
      // Like the live view, cancelled parts leave the line; the queue count stays as it was.
      if (outcome !== "COMPLETED") for (const [key, part] of parts) if (!part.verdict) parts.delete(key);
    } else if (e.kind === "fault") {
      fault = e.data.code;
      state = "Fault";
    }
  }
  for (const part of parts.values()) if (part.place === "queue") part.slot = waiting.indexOf(part.id);
  const list = [...parts.values()].sort((x, y) => x.id - y.id);
  return {
    batchId, settings: settings as Settings, outcome, state, fault, parts: list, produced,
    accepted: list.filter(p => p.verdict === "PASS").length,
    rejected: list.filter(p => p.verdict === "FAIL").length,
    depth: waiting.length, capacity: 4,
    a: {up: true},
    b: {up: !asleep, asleep, busy: list.some(p => p.place === "inspect"), path: null},
  };
}
