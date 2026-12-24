// The message log: one row per job or command, as on the classic dashboard.
import type {GatewayEvent, Snapshot} from "../live/types";

export interface Row { key: string; name: string; delivered: string; accepted: string; result: string }

export const jobLabel = (partId: number) => "Job " + String(partId).padStart(3, "0") + " · Part " + partId;

export function activityRows(data: Snapshot): Row[] {
  const groups = new Map<string, Row>();
  const operations = new Map<string, string>(data.commands.map(c => [c.cmd_id, c.action]));
  for (const event of data.recent_events as GatewayEvent[]) {
    const id = event.job_id || event.cmd_id;
    if (!id) continue;
    const key = (event.device || "Operator") + ":" + id;
    if (event.kind === "request_sent") {
      operations.set(key, event.data.operation);
      continue;
    }
    if (event.kind === "stale_message" && event.job_id && event.data.message_type === "done") {
      groups.set("stale:" + event.event_seq, {key: "stale:" + event.event_seq, delivered: "", accepted: "",
        name: event.device + " · Inspect · " + jobLabel(event.part_id!), result: "Ignored stale result · " + event.data.reason});
      continue;
    }
    if (event.kind !== "station_stage" && event.kind !== "operator_stage") continue;
    const what = event.job_id ? "Inspect · " + jobLabel(event.part_id!) : operations.get(key) || operations.get(id) || "Command";
    const row = groups.get(key) || {key, name: (event.device || "Operator") + " · " + what, delivered: "", accepted: "", result: ""};
    const at = (event.at_ms / 1000).toFixed(3) + " s";
    if (event.stage === "delivered") row.delivered = at;
    else if (event.stage === "accepted") row.accepted = at;
    else if (["completed", "failed", "rejected"].includes(event.stage!)) {
      row.result = event.data.result?.verdict || event.data.error?.code || event.data.error || event.stage;
    }
    groups.delete(key);
    groups.set(key, row);
  }
  return [...groups.values()].reverse();
}
