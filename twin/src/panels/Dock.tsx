import {useState} from "react";
import {mqttReady, send} from "../live/link";
import {open} from "../live/replay";
import {useLive} from "../live/store";
import type {Settings} from "../live/types";
import type {Line} from "../model/line";
import {CAPACITY, predict} from "../model/predict";

const FIELDS: [keyof Settings, string, number, number, number][] = [
  ["target", "Parts", 10, 1, 1000], ["production_ms", "Cycle, ms", 1000, 1, 60000],
  ["inspection_ms", "Inspect, ms", 800, 1, 60000], ["k", "Rule K", 1, -2147483648, 2147483647],
  ["n", "Rule N", 3, 1, 2147483647],
];

export function Dock({line}: {line: Line}) {
  const {snapshot, live, pending, transport} = useLive();
  const allowed = live && (transport === "HTTP" || mqttReady());
  const busy = !snapshot || !!snapshot.phase || !!pending;
  const inspected = line.accepted + line.rejected;
  const times = useLive(state => state.times);
  const [form, setForm] = useState<Settings>(() => Object.fromEntries(FIELDS.map(([name, , value]) => [name, value])) as unknown as Settings);
  const valid = FIELDS.every(([name, , , min, max]) => Number.isInteger(form[name]) && form[name] >= min && form[name] <= max);
  const forecast = valid ? predict(form) : null;
  const actual = line.outcome === "COMPLETED" && !times.paused && times.started !== undefined && times.ended !== undefined ?
    times.ended - times.started : null;
  const expected = actual !== null && line.settings ? predict(line.settings).finishMs : null;
  return (
    <section className="dock" aria-label="Batch">
      <form id="settings" onSubmit={event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        send("start", Object.fromEntries(FIELDS.map(([name]) => [name, Number(form.get(name))])) as unknown as Settings);
      }}>
        {FIELDS.map(([name, label, value, min, max]) => (
          <label key={name}>{label}
            <input name={name} type="number" min={min} max={max} step={1} defaultValue={value} required
              onChange={event => setForm({...form, [name]: event.target.value === "" ? NaN : Number(event.target.value)})} />
          </label>
        ))}
        <div className="buttons">
          <button type="submit" id="start" className="primary" disabled={!allowed || busy || !snapshot?.ready}>Start batch</button>
          <button type="button" id="pause" disabled={!allowed || busy || snapshot?.state !== "Running"} onClick={() => send("pause")}>Pause</button>
          <button type="button" id="resume" disabled={!allowed || busy || snapshot?.state !== "Paused"} onClick={() => send("resume")}>Resume</button>
          <button type="button" id="stop" className="danger"
            disabled={!allowed || !snapshot || ["Stopping", "Recovering"].includes(snapshot.phase ?? "")} onClick={() => send("stop")}>Stop</button>
        </div>
      </form>
      {forecast && <div className="forecast" data-alert={!!forecast.overflow}>
        <span>{forecast.overflow
          ? <><b>Queue will overflow</b> at part {forecast.overflow.part}, after {(forecast.overflow.atMs / 1000).toFixed(1)} s</>
          : <><b>Predicted {(forecast.finishMs / 1000).toFixed(1)} s</b> · queue peak {forecast.peak}/{CAPACITY} · {forecast.pass} pass, {forecast.fail} fail</>}</span>
        <button type="button" onClick={() => open("prediction", "Prediction", "prediction", forecast.events)}>Preview in 3D</button>
      </div>}
      <div className="progress">
        <span><span id="batch">{line.batchId ? "Batch " + line.batchId.slice(0, 8) : "No batch yet"}</span>
          <strong id="outcome" data-outcome={line.outcome ?? ""}>{line.batchId ? line.outcome ?? "In progress" : ""}</strong></span>
        <progress aria-label="Batch inspection progress" max={line.settings?.target || 1} value={inspected} />
        <span><span id="inspected">{inspected} / {line.settings?.target ?? 0}</span> inspected · part fails when (number + K) divides by N</span>
        {actual !== null && expected !== null && <span id="accuracy">Predicted {(expected / 1000).toFixed(1)} s · actual {(actual / 1000).toFixed(1)} s</span>}
      </div>
    </section>
  );
}
