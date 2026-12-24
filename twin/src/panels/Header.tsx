import {useEffect, useState} from "react";
import {experiment} from "../live/link";
import {useLive} from "../live/store";

function Lamp({board}: {board: "A" | "B"}) {
  const {snapshot, live} = useLive();
  const [, tick] = useState(0);
  const received = useLive(state => state.snapshot);
  const [at, setAt] = useState(Date.now());
  useEffect(() => setAt(Date.now()), [received]);
  useEffect(() => { const timer = setInterval(() => tick(n => n + 1), 500); return () => clearInterval(timer); }, []);
  const device = live ? snapshot?.devices[board] : undefined;
  const sleeping = board === "B" && live ? snapshot?.station.sleeping : null;
  let tone = "off", text = "Unknown", beat = "No heartbeat";
  if (sleeping) {
    tone = "hold"; text = "Asleep"; beat = "Planned";
  } else if (device) {
    tone = device.connected ? "ok" : "bad";
    text = device.connected ? "Connected" : "Disconnected";
    if (device.connected && device.heartbeat_age_ms !== null) {
      beat = "Heartbeat " + ((device.heartbeat_age_ms + Date.now() - at) / 1000).toFixed(1) + " s ago";
    }
  }
  const name = board === "A" ? "production" : "inspection";
  return (
    <div className="lamp" data-tone={tone}>
      <b>{board}</b>
      <span id={name + "-link"}>{text}</span>
      <small id={name + "-heartbeat"}>{beat}</small>
    </div>
  );
}

export function Header({bright, setBright}: {bright: boolean; setBright: (on: boolean) => void}) {
  const {snapshot, live, everLive} = useLive();
  const bench = snapshot?.mode === "benchmark";
  const state = bench ? snapshot!.benchmark?.state ?? "Idle" : snapshot?.phase || snapshot?.state || "Idle";
  const canSwitch = live && snapshot?.state === "Idle" && !snapshot.phase && snapshot.benchmark?.state !== "Running";
  return (
    <header className="top">
      <div className="brand">
        <h1>Inspection line</h1>
        <p>MCT 431 · Industrial Networks</p>
      </div>
      <nav className="modes" aria-label="Operating mode">
        {(["production", "benchmark"] as const).map(mode => (
          <button key={mode} type="button" id={mode} aria-pressed={(snapshot?.mode ?? "production") === mode}
            disabled={!canSwitch || snapshot?.mode === mode} onClick={() => experiment(mode)}>
            {mode === "production" ? "Production" : "Benchmarking"}</button>
        ))}
      </nav>
      <span id="state" className="state" data-state={bench ? state : snapshot?.state || "Idle"}>{state}</span>
      <Lamp board="A" />
      <Lamp board="B" />
      <span id="live" className="live" role="status" data-stale={!live && everLive}>
        {live ? "Live" : everLive ? "Stale · reconnecting" : "Connecting"}
      </span>
      <div className="tools">
        <button type="button" aria-pressed={bright} onClick={() => setBright(!bright)}>Bright room</button>
        <a href="/classic">Classic dashboard</a>
      </div>
    </header>
  );
}
