// Shapes sent by the Python gateway (gateway/controller.py, gateway/station.py).
export type Verdict = "PASS" | "FAIL";

export interface Part { part_id: number; job_id: string | null; verdict: Verdict | null; stage: string }

export interface Settings { target: number; production_ms: number; inspection_ms: number; k: number; n: number }

export interface Batch {
  batch_id: string; settings: Settings; outcome: string | null;
  suspended: boolean; interruptions: number;
  produced: number; accepted: number; rejected: number; parts: Part[];
}

export interface GatewayEvent {
  event_seq: number; at_ms: number; kind: string; stage: string | null; data: Record<string, any>;
  device: string | null; batch_id: string | null; cmd_id: string | null;
  job_id: string | null; part_id: number | null;
}

export interface Station {
  info: {fw?: string; path?: "direct" | "relay"; ip?: string; rssi?: number; wake?: string; sensor_ok?: boolean; sleeps?: number};
  sleeping: {reason: "sensor" | "network" | "inactivity"; wake_s: number; for_s: number} | null;
  idle_s: number; path: "direct" | "relay" | null; desired_path: string | null; sensor_request: string;
  waking: boolean; relay_url: string | null; rtt_ms: number | null; encrypted: boolean;
  sample: Partial<Record<"tx" | "rx", {type: string; size: number; wire: string; plain: object}>>;
  ota: {state: string; size?: number; offset?: number; version?: string; previous?: string; error?: string};
}

export interface Device { connected: boolean; boot_id: string | null; heartbeat_age_ms: number | null }

export interface Snapshot {
  type: "snapshot"; gateway_id: string; event_seq: number; state: string; phase: string | null;
  ready: boolean; fault: string | null; mode: "production" | "benchmark"; benchmark: any; mqtt: boolean;
  devices: {A: Device; B: Device};
  queue: {capacity: number; depth: number; waiting_part_ids: number[]; active_job_id: string | null};
  batch: Batch | null; station: Station;
  commands: {cmd_id: string; action: string; stage: string; error?: string}[];
  recent_events: GatewayEvent[];
}
