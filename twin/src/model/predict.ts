// What the line should do with these settings, as the same kind of events the gateway records.
import type {GatewayEvent, Settings} from "../live/types";

export const CAPACITY = 4;
export const OVERHEAD_MS = 30;  // measured on the bench: verdicts arrive 15 to 80 ms after the inspection time

export interface Prediction {
  events: GatewayEvent[]; finishMs: number; peak: number; pass: number; fail: number;
  overflow: {part: number; atMs: number} | null;
}

export const fails = (part: number, k: number, n: number) => (part + k) % n === 0;

export function predict(settings: Settings, overheadMs = OVERHEAD_MS): Prediction {
  const {target, production_ms, inspection_ms, k, n} = settings;
  const events: GatewayEvent[] = [];
  const add = (at_ms: number, kind: string, extra: Partial<GatewayEvent> = {}) => events.push({
    event_seq: events.length + 1, at_ms, kind, stage: null, data: {}, device: null, batch_id: "prediction",
    cmd_id: null, job_id: null, part_id: null, ...extra,
  });
  add(0, "station_stage", {stage: "completed", data: {result: settings}});
  add(0, "operator_stage", {stage: "completed", data: {result: {state: "Running"}}});
  const waiting: number[] = [];
  let inspecting: {part: number; done: number} | null = null;
  let made = 0, peak = 0, pass = 0, fail = 0, now = 0;
  const dispatch = () => {
    if (inspecting || !waiting.length) return;
    const part = waiting.shift()!;
    add(now, "queue_changed", {part_id: part});
    add(now, "request_sent", {part_id: part, device: "B", data: {operation: "inspect"}});
    inspecting = {part, done: now + inspection_ms + overheadMs};
  };
  while (pass + fail < target) {
    const arrival = made < target ? (made + 1) * production_ms : Infinity;
    const running = inspecting as {part: number; done: number} | null;
    // A verdict that lands on the same instant as a new part frees B first.
    if (running && running.done <= arrival) {
      now = running.done;
      const verdict = fails(running.part, k, n) ? "FAIL" : "PASS";
      verdict === "PASS" ? pass++ : fail++;
      add(now, "verdict", {part_id: running.part, device: "B", data: {verdict}});
      inspecting = null;
    } else {
      now = arrival;
      made++;
      if (waiting.length === CAPACITY) {
        add(now, "part_stage", {part_id: made, device: "A", stage: "rejected"});
        add(now, "batch_outcome", {data: {outcome: "FAULTED"}});
        add(now, "fault", {part_id: made, data: {code: "QUEUE_FULL"}});
        return {events, finishMs: now, peak: CAPACITY, pass, fail, overflow: {part: made, atMs: now}};
      }
      waiting.push(made);
      add(now, "queue_changed", {part_id: made, device: "A"});
    }
    dispatch();
    peak = Math.max(peak, waiting.length);
  }
  add(now, "batch_outcome", {data: {outcome: "COMPLETED"}});
  return {events, finishMs: now, peak, pass, fail, overflow: null};
}
