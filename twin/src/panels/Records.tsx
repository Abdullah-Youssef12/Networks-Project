// Milestone 1 evidence (parts and messages) and how commands are sent (Milestone 2 MQTT).
import {loginMqtt, mqttReady} from "../live/link";
import {useLive} from "../live/store";
import {activityRows} from "../model/activity";
import type {Selection} from "../scene/Stations";

export function Records({select}: {select: (selection: Selection) => void}) {
  const {snapshot} = useLive();
  const parts = snapshot?.batch?.parts ?? [];
  const rows = snapshot ? activityRows(snapshot) : [];
  return (
    <>
      <h3>Parts in this batch</h3>
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Parts">
        <table>
          <thead><tr><th scope="col">Part</th><th scope="col">Stage</th><th scope="col">Verdict</th><th scope="col">Job ID</th></tr></thead>
          <tbody id="parts">
            {parts.map(part => (
              <tr key={part.part_id}>
                <td><button type="button" onClick={() => select({kind: "part", id: part.part_id})} aria-label={"Details of part " + part.part_id}>{part.part_id}</button></td>
                <td>{part.stage}</td>
                <td className={part.verdict?.toLowerCase()}>{part.verdict ?? "—"}</td>
                <td title={part.job_id ?? ""}>{part.job_id?.slice(0, 8) ?? "—"}</td>
              </tr>
            ))}
            {!parts.length && <tr><td colSpan={4}>Start a batch to see its parts</td></tr>}
          </tbody>
        </table>
      </div>
      <h3>Message log</h3>
      <p className="note">Times are seconds since the gateway started.</p>
      <div className="table-wrap" tabIndex={0} role="region" aria-label="Message log">
        <table>
          <thead><tr><th scope="col">Message</th><th scope="col">Delivered</th><th scope="col">Accepted</th><th scope="col">Result</th></tr></thead>
          <tbody id="activity">
            {rows.map(row => <tr key={row.key}><td>{row.name}</td><td>{row.delivered}</td><td>{row.accepted}</td>
              <td className={row.result === "PASS" ? "pass" : row.result === "FAIL" ? "fail" : undefined}>{row.result}</td></tr>)}
            {!rows.length && <tr><td colSpan={4}>Messages appear here</td></tr>}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function Route() {
  const {transport, brokerState, pending} = useLive();
  const ready = brokerState === "connected";
  return (
    <>
      <label>Send commands by
        <select id="transport" value={transport} disabled={!!pending}
          onChange={event => useLive.setState({transport: event.target.value as "HTTP" | "MQTT"})}>
          <option>HTTP</option><option>MQTT</option>
        </select>
      </label>
      {transport === "MQTT" && !ready && (
        <form id="login" className="stack" onSubmit={event => {
          event.preventDefault();
          const input = event.currentTarget.elements.namedItem("password") as HTMLInputElement;
          loginMqtt(input.value);
          input.value = "";
        }}>
          <label>Operator password<input type="password" id="credential" name="password" required autoComplete="current-password" /></label>
          <button type="submit">Connect to MQTT</button>
        </form>
      )}
      {transport === "MQTT" && <p id="broker-state" role="status">{
        brokerState === "connecting" ? "Connecting to the broker" : brokerState === "failed" ? "MQTT disconnected. Check credentials and broker." :
        ready ? (mqttReady() ? "MQTT connected" : "Waiting for MQTT status") : ""}</p>}
    </>
  );
}
