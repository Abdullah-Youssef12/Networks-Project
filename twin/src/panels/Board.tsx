// Board B: power, sleep, network path, encryption and firmware updates.
import {useState} from "react";
import {station, uploadFirmware} from "../live/link";
import {useLive} from "../live/store";

export function Board() {
  const {snapshot, live} = useLive();
  const [error, setError] = useState<string | null>(null);
  if (!snapshot) return <p className="note">Waiting for the gateway.</p>;
  const s = snapshot.station, info = s.info, ota = s.ota;
  const connected = live && snapshot.devices.B.connected;
  const sleeping = live && !!s.sleeping;
  const updating = ["starting", "sending", "verifying", "restarting"].includes(ota.state);
  const sensorBad = info.sensor_ok === false || s.sleeping?.reason === "sensor";
  const idle = snapshot.state === "Idle" && !snapshot.phase && snapshot.mode === "production";
  const progress = ota.size ? (ota.offset || 0) / ota.size : 0;
  const update = ({
    idle: "", starting: "Asking B to prepare its spare slot…",
    sending: "Sending " + ota.version + ": " + Math.round(100 * progress) + "%",
    verifying: "B is checking the size and SHA-256…",
    restarting: "Restarting on " + ota.version + ". B keeps it only if it reaches the gateway.",
    done: "Updated from " + ota.previous + " to " + ota.version + ".", failed: "Update failed: " + ota.error,
  } as Record<string, string>)[ota.state] ?? "";
  const wake = ({boot: "Power on", timer: "Sleep timer", button: "BOOT button", restart: "Restart"} as Record<string, string>)[info.wake ?? ""] ?? "—";
  return (
    <>
      <dl className="rows">
        {[["Firmware", info.fw ?? "—"], ["Network", !connected ? "Offline" : s.path === "relay" ? "Second network" : "Main network"],
          ["Address", info.ip ?? "—"], ["Signal", info.rssi === undefined ? "—" : info.rssi + " dBm"],
          ["Last reply", s.rtt_ms ? s.rtt_ms + " ms" : "—"], ["Encryption", s.encrypted ? "AES-256-GCM" : "Off"],
          ["Last wake", wake], ["Sleeps", info.sleeps ?? "—"]].map(([name, value]) =>
          <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
      </dl>
      <h3>Sleep and recovery</h3>
      <div className="buttons">
        <button type="button" id="sensor-fail" className="danger" disabled={!connected || updating || sensorBad} onClick={() => station("sensor_fail")}>Fail the sensor</button>
        <button type="button" id="sensor-clear" disabled={!live || !sensorBad} onClick={() => station("sensor_clear")}>Repair the sensor</button>
        <button type="button" id="wake" disabled={!sleeping || s.sleeping?.reason === "sensor"} onClick={() => station("wake")}>Wake now</button>
      </div>
      <form className="row" onSubmit={event => {
        event.preventDefault();
        station("idle_timeout", Number(new FormData(event.currentTarget).get("idle")));
      }}>
        <label>Sleep after idle, s<input id="idle" name="idle" type="number" min={0} max={3600} defaultValue={s.idle_s} key={s.idle_s} required /></label>
        <button type="submit">Set</button>
        <small>0 keeps it awake</small>
      </form>
      <h3>Network</h3>
      <div className="buttons">
        {(["direct", "relay"] as const).map(path => (
          <button key={path} type="button" id={"path-" + path} aria-pressed={connected && s.path === path}
            disabled={!connected || !idle || updating || s.path === path || (path === "relay" && !s.relay_url)}
            onClick={() => station("network", path)}>{path === "direct" ? "Main network" : "Second network"}</button>
        ))}
      </div>
      {s.desired_path && <p className="note">Switching B to the {s.desired_path === "relay" ? "second network" : "main network"}.</p>}
      {(["tx", "rx"] as const).map(direction => {
        const item = s.sample[direction];
        return item && (
          <details key={direction}>
            <summary>{direction === "tx" ? "Gateway to B" : "B to gateway"} · {item.type} · {item.size} bytes</summary>
            <pre>{item.wire.match(/../g)?.join(" ")}{item.size * 2 > item.wire.length ? " …" : ""}</pre>
            <pre className="open">{JSON.stringify(item.plain, null, 1)}</pre>
          </details>
        );
      })}
      <h3>Firmware update</h3>
      <form className="stack" onSubmit={async event => {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form);
        setError(null);
        setError(await uploadFirmware(data.get("file") as File, String(data.get("password"))));
        (form.elements.namedItem("password") as HTMLInputElement).value = "";
      }}>
        <label>Firmware file (firmware.bin)<input type="file" id="ota-file" name="file" accept=".bin" required /></label>
        <label>Operator password<input type="password" id="ota-password" name="password" required autoComplete="current-password" /></label>
        <button type="submit" id="ota-send" className="primary" disabled={!connected || !idle || updating}>Update board B</button>
      </form>
      {updating && <progress id="ota-progress" aria-label="Update progress" max={1} value={progress} />}
      <p id="ota-state" role="status">{error || update}</p>
    </>
  );
}
