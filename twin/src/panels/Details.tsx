import {useLive} from "../live/store";
import type {Line} from "../model/line";
import {Board} from "./Board";
import type {Selection} from "../scene/Stations";

const at = (value?: number) => value === undefined ? "Not yet" : (value / 1000).toFixed(3) + " s";

function Facts({rows}: {rows: [string, React.ReactNode][]}) {
  return <dl>{rows.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>;
}

export function Details({selection, line, close}: {selection: Selection; line: Line; close: () => void}) {
  const {snapshot, times} = useLive();
  if (!selection || !snapshot) return null;
  const info = snapshot.station.info;
  let title = "";
  let body: React.ReactNode = null;
  if (selection.kind === "part") {
    const part = snapshot.batch?.parts.find(p => p.part_id === selection.id);
    const record = times.parts[selection.id] ?? {};
    title = "Part " + selection.id;
    body = <Facts rows={[["Job ID", part?.job_id ?? "None"], ["Stage", part?.stage ?? "Unknown"],
      ["Verdict", part?.verdict ?? "Not yet"], ["Reached the gateway", at(record.arrived)],
      ["Delivered to B", at(record.delivered)], ["Accepted by B", at(record.accepted)], ["Verdict received", at(record.verdict)]]} />;
  } else if (selection.kind === "a") {
    title = "Station A · production";
    body = <Facts rows={[["Link", "USB serial"], ["State", line.a.up ? "Connected" : "Disconnected"],
      ["Parts made", line.produced], ["Cycle", line.settings ? line.settings.production_ms + " ms" : "Not set"]]} />;
  } else if (selection.kind === "b") {
    title = "Station B · inspection";
    body = <Board />;
  } else {
    const parts = (snapshot.batch?.parts ?? []).filter(p => p.verdict === selection.verdict);
    title = selection.verdict === "PASS" ? "Pass bin" : "Fail bin";
    body = <Facts rows={[["Parts", parts.length], ["Numbers", parts.map(p => p.part_id).join(", ") || "None yet"]]} />;
  }
  return (
    <aside className="details" aria-label={title}>
      <header><h2>{title}</h2><button type="button" onClick={close} aria-label="Close details">✕</button></header>
      {body}
      <p className="note">Machine shapes are illustrative. Every value and movement comes from the gateway.</p>
    </aside>
  );
}
