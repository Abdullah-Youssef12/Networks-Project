// Playing a recording (or a prediction). It never talks to the line.
import {create} from "zustand";
import {setNotice} from "./store";
import type {GatewayEvent} from "./types";

export interface Playback {
  source: "recorded" | "file" | "prediction"; title: string; batchId: string; events: GatewayEvent[];
  start: number; end: number; at: number; playing: boolean; speed: number; seeks: number;
}

export const useReplay = create<{play: Playback | null}>(() => ({play: null}));

const set = (change: Partial<Playback>) => useReplay.setState(({play}) => ({play: play && {...play, ...change}}));

export function open(source: Playback["source"], title: string, batchId: string, events: GatewayEvent[]) {
  const start = events[0].at_ms, end = events[events.length - 1].at_ms;
  useReplay.setState({play: {source, title, batchId, events, start, end, at: start, playing: true, speed: 1, seeks: 0}});
}
export const close = () => useReplay.setState({play: null});
export const toggle = () => useReplay.setState(({play}) => {
  if (!play) return {play};
  const rewind = !play.playing && play.at >= play.end;
  return {play: {...play, playing: !play.playing, at: rewind ? play.start : play.at, seeks: play.seeks + (rewind ? 1 : 0)}};
});
export const seek = (at: number) => set({at, playing: false, seeks: (useReplay.getState().play?.seeks ?? 0) + 1});
export const setSpeed = (speed: number) => set({speed});

let last = performance.now();
setInterval(() => {
  const now = performance.now(), passed = now - last;
  last = now;
  const play = useReplay.getState().play;
  if (!play?.playing) return;
  const at = Math.min(play.end, play.at + passed * play.speed);
  set({at, playing: at < play.end});
}, 50);

export interface Recorded { batch_id: string; outcome: string; accepted: number; rejected: number; started_ms: number; ended_ms: number; settings: Record<string, number> }

export async function list(): Promise<Recorded[]> {
  const response = await fetch("/api/batches");
  return response.ok ? response.json() : [];
}

export async function events(batchId: string): Promise<GatewayEvent[]> {
  const response = await fetch("/api/batches/" + batchId);
  if (!response.ok) throw new Error("The gateway no longer has this batch");
  return response.json();
}

export async function save(batchId: string) {
  const file = new Blob([JSON.stringify({type: "inspection-line-recording", v: 1, batch_id: batchId, events: await events(batchId)})],
    {type: "application/json"});
  const link = document.createElement("a");
  link.href = URL.createObjectURL(file);
  link.download = "batch-" + batchId.slice(0, 8) + ".json";
  link.click();
  URL.revokeObjectURL(link.href);
}

export async function openFile(file: File) {
  try {
    const data = JSON.parse(await file.text());
    const good = data?.type === "inspection-line-recording" && Array.isArray(data.events) && data.events.length &&
      data.events.every((e: any) => typeof e.at_ms === "number" && typeof e.kind === "string" && e.data);
    if (!good) throw new Error("bad");
    open("file", file.name, String(data.batch_id), data.events);
  } catch {
    setNotice("That file is not a saved batch from this page.", true);
  }
}
