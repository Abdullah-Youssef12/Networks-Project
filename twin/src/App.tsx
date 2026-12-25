import {lazy, Suspense, useEffect, useMemo, useState} from "react";
import {close as closeReplay, useReplay} from "./live/replay";
import {useLive} from "./live/store";
import {STEPS} from "./model/demo";
import {EMPTY_LINE, fromEvents, fromSnapshot} from "./model/line";
import {Bench} from "./panels/Bench";
import {Board} from "./panels/Board";
import {Details} from "./panels/Details";
import {Hud} from "./panels/Hud";
import {Records, Route} from "./panels/Records";
import {Demo} from "./panels/Demo";
import {Batches, Player} from "./panels/Replay";
import {Wire} from "./panels/Wire";
import {Dock} from "./panels/Dock";
import {Header} from "./panels/Header";
import type {Selection} from "./scene/Stations";
import type {Focus} from "./scene/Scene";

const PANELS = [["board", "Board B"], ["records", "Parts and log"], ["replay", "Replay"], ["route", "Commands"]] as const;

const Scene = lazy(() => import("./scene/Scene"));
const webgl = (() => { try { return !!document.createElement("canvas").getContext("webgl2"); } catch { return false; } })();

function useMedia(query: string) {
  const [match, setMatch] = useState(() => matchMedia(query).matches);
  useEffect(() => {
    const list = matchMedia(query);
    const change = () => setMatch(list.matches);
    list.addEventListener("change", change);
    return () => list.removeEventListener("change", change);
  }, [query]);
  return match;
}

export function App() {
  const snapshot = useLive(state => state.snapshot);
  const notice = useLive(state => state.notice);
  const [selection, setSelection] = useState<Selection>(null);
  const [panel, setPanel] = useState<string | null>(null);
  // One side card at a time, so the line stays visible.
  const select = (next: Selection) => { setSelection(next); if (next) setPanel(null); };
  const bench = snapshot?.mode === "benchmark";
  const [bright, setBright] = useState(() => localStorage.getItem("bright") === "1");
  const still = useMedia("(prefers-reduced-motion: reduce)");
  const play = useReplay(state => state.play);
  const times = useLive(state => state.times);
  const [network, setNetwork] = useState(false);
  const [step, setStep] = useState<number | null>(null);
  const live = useMemo(() => snapshot ? fromSnapshot(snapshot) : EMPTY_LINE, [snapshot]);
  const line = useMemo(() => play ? fromEvents(play.batchId, play.events, play.at) : live, [play, live]);
  const shown = play ? play.events.filter(e => e.at_ms <= play.at).slice(-60) : snapshot?.recent_events ?? [];
  const verdicts = (play ? shown.filter(e => e.kind === "verdict").map(e => e.at_ms)
    : Object.values(times.parts).flatMap(p => p.verdict === undefined ? [] : [p.verdict])).sort((x, y) => x - y);
  useEffect(() => { if (play) { setSelection(null); setStep(null); } }, [!!play]);
  useEffect(() => { if (bench) closeReplay(); }, [bench]);
  useEffect(() => { localStorage.setItem("bright", bright ? "1" : "0"); }, [bright]);
  const demo = step === null ? null : STEPS[step];
  useEffect(() => { if (demo) setNetwork(demo.view === "network"); }, [step]);
  const focus: Focus = network ? "network" : line.state === "Fault" ? (line.a.up ? "b" : "a") : demo?.focus ?? "line";
  const fault = snapshot?.fault;
  const missing = snapshot?.batch?.suspended ? [!snapshot.devices.A.connected && "A",
    (!snapshot.devices.B.connected || snapshot.station.info.sensor_ok === false) && "B"].filter(Boolean) : null;
  const waiting = !missing ? "" : missing.length
    ? " · waiting for station " + missing.join(" and ") + ", the batch will continue" : " · restoring the batch";
  return (
    <div className="app" data-bright={bright}>
      <Header bright={bright} setBright={setBright} />
      <main>
        <div className="stage">
          {webgl ? <Suspense fallback={<p className="loading">Building the line…</p>}>
            <Scene line={line} events={shown} gatewayId={play ? "replay:" + play.batchId + ":" + play.seeks : snapshot?.gateway_id ?? ""}
              select={play ? () => {} : select} focus={focus} still={still} bright={bright} ghost={play?.source === "prediction"}
              network={network && !play ? snapshot : false} />
          </Suspense> : <p className="loading">This browser cannot draw 3D. <a href="/classic">Open the classic dashboard</a>.</p>}
        </div>
        {(fault || notice) && <p className="notice" id="notice" role="status" data-alert={!!fault || !!notice?.alert}>
          {fault ? "Fault · " + fault + waiting : notice!.text}</p>}
        {!bench && !network && step === null && <Hud line={line} events={shown} verdicts={verdicts} />}
        {network && !play && !bench && <Wire />}
        {step !== null && !bench && <Demo step={step} setStep={setStep} openBoard={() => { setSelection(null); setPanel("board"); }}
          close={() => { setStep(null); setNetwork(false); }} />}
        {play && <p className="watermark" data-source={play.source}>{play.source === "prediction" ? "Prediction, not the line" : "Replay, not live"}</p>}
        <Bench />
        <Details selection={selection} line={line} close={() => select(null)} />
        <nav className="rail" aria-label="Panels">
          {!play && !bench && <button type="button" aria-pressed={network} onClick={() => { setNetwork(!network); setPanel(null); }}>Two networks</button>}
          {!play && !bench && <button type="button" aria-pressed={step !== null}
            onClick={() => { if (step === null) setStep(0); else { setStep(null); setNetwork(false); } }}>Guided demo</button>}
          {PANELS.filter(([id]) => !play || id === "replay").map(([id, name]) => <button key={id} type="button" data-panel={id} aria-expanded={panel === id}
            onClick={() => { setSelection(null); setPanel(panel === id ? null : id); }}>{name}</button>)}
        </nav>
        {/* Always in the page, only shown when opened, so the records keep their place. */}
        {PANELS.map(([id, name]) => (
          <aside key={id} className="details drawer" data-open={panel === id} aria-label={name} inert={panel !== id}>
            <header><h2>{name}</h2><button type="button" onClick={() => setPanel(null)} aria-label="Close panel">✕</button></header>
            {id === "board" ? selection?.kind !== "b" && <Board /> : id === "records" ? <Records select={select} /> :
              id === "replay" ? <Batches shown={panel === "replay"} done={() => { setPanel(null); setNetwork(false); }} /> : <Route />}
          </aside>
        ))}
      </main>
      <Player />
      {!bench && <div className="controls" hidden={!!play}><Dock line={live} /></div>}
    </div>
  );
}
