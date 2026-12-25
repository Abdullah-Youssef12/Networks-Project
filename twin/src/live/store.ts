import {create} from "zustand";
import {NOTHING, observe, Seen} from "../model/demo";
import type {Snapshot} from "./types";

export interface PartTimes { arrived?: number; delivered?: number; accepted?: number; verdict?: number }

interface Live {
  snapshot: Snapshot | null;
  live: boolean;
  everLive: boolean;
  notice: {text: string; alert: boolean} | null;
  pending: {gateway_id: string; cmd_id: string; action: string} | null;
  transport: "HTTP" | "MQTT";
  brokerState: "off" | "connecting" | "connected" | "failed";
  seen: Seen;
  times: {batch: string; parts: Record<number, PartTimes>; started?: number; ended?: number; paused?: boolean};
}

export const useLive = create<Live>(() => ({
  snapshot: null, live: false, everLive: false, notice: null, pending: null,
  transport: "HTTP", brokerState: "off", seen: NOTHING, times: {batch: "", parts: {}},
}));

export const setNotice = (text = "", alert = false) => useLive.setState({notice: text ? {text, alert} : null});

/** Remember when each part moved; the gateway only keeps the latest hundred events. */
export function collectTimes(snapshot: Snapshot) {
  const batch = snapshot.batch?.batch_id ?? "";
  const current = useLive.getState().times;
  const parts: Record<number, PartTimes> = current.batch === batch ? {...current.parts} : {};
  for (const e of snapshot.recent_events) {
    if (!e.part_id || e.batch_id !== batch) continue;
    const record = {...parts[e.part_id]};
    if (e.kind === "part_stage" && e.stage === "delivered") record.arrived ??= e.at_ms;
    if (e.kind === "station_stage" && e.device === "B" && (e.stage === "delivered" || e.stage === "accepted")) {
      record[e.stage] ??= e.at_ms;
    }
    if (e.kind === "verdict") record.verdict ??= e.at_ms;
    parts[e.part_id] = record;
  }
  // For comparing with the prediction: when production began and ended, and whether it was paused.
  const before = current.batch === batch ? current : undefined;
  let {started, ended, paused} = before ?? {};
  for (const e of snapshot.recent_events) {
    if (e.batch_id !== batch) continue;
    if (e.kind === "operator_stage" && e.stage === "completed" && e.data.result?.state === "Running") started ??= e.at_ms;
    if (e.kind === "batch_outcome") ended ??= e.at_ms;
  }
  paused ||= snapshot.state === "Paused" || !!snapshot.batch?.interruptions;  // an interrupted run has no fair time
  useLive.setState({times: {batch, parts, started, ended, paused}});
}
