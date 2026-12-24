import {describe, expect, it} from "vitest";
import type {GatewayEvent, Settings} from "../live/types";
import recording from "./fixtures/batch.json";
import {fromEvents} from "./line";
import {predict} from "./predict";

const events = recording.events as GatewayEvent[];
const end = events[events.length - 1].at_ms;
const settings = (change: Partial<Settings> = {}): Settings => ({target: 10, production_ms: 1000, inspection_ms: 800, k: 1, n: 3, ...change});

describe("replaying a batch recorded on the boards", () => {
  it("ends with the recorded counts and failed parts", () => {
    const line = fromEvents(recording.batch_id, events, end);
    expect([line.outcome, line.produced, line.accepted, line.rejected, line.depth]).toEqual(["COMPLETED", 10, 7, 3, 0]);
    expect(line.parts.filter(p => p.verdict === "FAIL").map(p => p.id)).toEqual([2, 5, 8]);
  });
  it("starts empty and fills in order", () => {
    expect(fromEvents(recording.batch_id, events, events[0].at_ms).parts).toEqual([]);
    const order = events.filter(e => e.kind === "verdict").map(e => fromEvents(recording.batch_id, events, e.at_ms).accepted +
      fromEvents(recording.batch_id, events, e.at_ms).rejected);
    expect(order).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  });
});

describe("prediction", () => {
  it("finishes one inspection after the last part", () => {
    const p = predict(settings(), 30);
    expect([p.finishMs, p.pass, p.fail, p.overflow]).toEqual([10830, 7, 3, null]);
  });
  it("overflows when the fifth part has to wait", () => {
    const p = predict(settings({production_ms: 300, inspection_ms: 3000}), 30);
    expect(p.overflow).toEqual({part: 6, atMs: 1800});
    expect(fromEvents("prediction", p.events, p.finishMs).state).toBe("Fault");
  });
  it("draws the same line when replayed", () => {
    const p = predict(settings({target: 12, production_ms: 700, inspection_ms: 1000}));
    const line = fromEvents("prediction", p.events, p.finishMs);
    expect([line.outcome, line.accepted, line.rejected]).toEqual(["COMPLETED", p.pass, p.fail]);
  });
});
