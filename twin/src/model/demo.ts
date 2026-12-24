// The guided demo: seven steps from docs/bonus.md. Each ticks only on evidence from the gateway.
import type {Snapshot} from "../live/types";

export interface Seen {
  batch: boolean; encrypted: boolean; relayBatch: boolean;
  slept: {sensor: boolean; inactivity: boolean; network: boolean};
  woke: {sensor: boolean; inactivity: boolean; network: boolean};
  updated: boolean; relayLost: boolean; lastBatch: string | null; batchPath: string | null;
}

export const NOTHING: Seen = {
  batch: false, encrypted: false, relayBatch: false, slept: {sensor: false, inactivity: false, network: false},
  woke: {sensor: false, inactivity: false, network: false}, updated: false, relayLost: false, lastBatch: null, batchPath: null,
};

/** Add what one snapshot proves. A batch counts only if it was running while this page watched. */
export function observe(seen: Seen, s: Snapshot, before: Snapshot | null): Seen {
  const next: Seen = {...seen, slept: {...seen.slept}, woke: {...seen.woke}};
  const asleep = s.station.sleeping?.reason;
  const connected = s.devices.B.connected;
  if (asleep) next.slept[asleep] = true;
  if (before?.devices.B.connected && !connected && !asleep && before.station.path === "relay") next.relayLost = true;
  if (connected && !asleep) {
    for (const reason of ["sensor", "inactivity"] as const) if (next.slept[reason]) next.woke[reason] = true;
    if (next.slept.network || next.relayLost) next.woke.network = true;
  }
  const batch = s.batch;
  if (batch && !batch.outcome) {
    next.batchPath = batch.batch_id === next.lastBatch && next.batchPath !== s.station.path ? "mixed" : s.station.path;
    next.lastBatch = batch.batch_id;
  }
  if (batch?.outcome === "COMPLETED" && batch.batch_id === next.lastBatch) {
    next.batch = true;
    if (next.batchPath === "relay") next.relayBatch = true;
  }
  if (s.station.encrypted && s.station.sample.tx && s.station.sample.rx) next.encrypted = true;
  if (s.station.ota.state === "done") next.updated = true;
  return next;
}

export interface Step {
  title: string; todo: string; view: "line" | "network"; focus: "line" | "a" | "b"; panel?: "board";
  done: (seen: Seen) => boolean; evidence: (seen: Seen, s: Snapshot) => string;
}

export const STEPS: Step[] = [
  {title: "The line", todo: "Start a 10-part batch. Click a part to show its job ID and times.", view: "line", focus: "line",
    done: seen => seen.batch, evidence: (_, s) => s.batch ? s.batch.accepted + " pass, " + s.batch.rejected + " fail" : "No batch yet"},
  {title: "Encryption", todo: "Compare the bytes on the wire with the decoded text. In Wireshark, filter tcp.port == 9000: no job IDs or verdicts are readable.",
    view: "network", focus: "line", done: seen => seen.encrypted,
    evidence: (_, s) => s.station.encrypted ? "AES-256-GCM, last message " + (s.station.sample.tx?.size ?? "—") + " bytes" : "Not encrypted"},
  {title: "Two networks", todo: "In Board B, press Second network. Then run another batch.", view: "network", focus: "line", panel: "board",
    done: seen => seen.relayBatch, evidence: (_, s) => s.station.path === "relay" ? "B is on the second network at " + (s.station.info.ip ?? "—") : "B is on the main network"},
  {title: "Sensor failure", todo: "In Board B, fail the sensor (or press BOOT). B reports it and sleeps. Then repair it.", view: "line", focus: "b", panel: "board",
    done: seen => seen.woke.sensor, evidence: seen => seen.woke.sensor ? "Slept and recovered" : seen.slept.sensor ? "Asleep: waiting for the repair" : "Waiting for the failure"},
  {title: "Inactivity", todo: "In Board B, set Sleep after idle to 20 and wait. Start batch wakes it. Then set it back to 120.", view: "line", focus: "b", panel: "board",
    done: seen => seen.woke.inactivity, evidence: (seen, s) => seen.woke.inactivity ? "Slept and woke" : seen.slept.inactivity ? "Asleep: press Start batch or Wake" : "Idle limit " + s.station.idle_s + " s"},
  {title: "Network drop", todo: "With B on the second network, turn that hotspot off. B retries, then sleeps. Turn it back on.", view: "network", focus: "line",
    done: seen => seen.woke.network, evidence: seen => seen.woke.network ? "B came back by itself" : seen.relayLost || seen.slept.network ? "B is out of reach" : "Waiting for the drop"},
  {title: "Update over the air", todo: "In Board B, upload inspection-next firmware with the operator password.", view: "line", focus: "b", panel: "board",
    done: seen => seen.updated, evidence: (_, s) => s.station.ota.state === "idle" ? "Firmware " + (s.station.info.fw ?? "—") : "Update " + s.station.ota.state},
];
