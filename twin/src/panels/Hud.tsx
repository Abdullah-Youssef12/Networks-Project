// Figures over the scene. All of them are counted from what the gateway reported.
import {useEffect, useRef, useState} from "react";
import type {GatewayEvent} from "../live/types";
import type {Line} from "../model/line";

/** Counts up to the new value instead of jumping. */
function Count({value, digits = 0}: {value: number; digits?: number}) {
  const [shown, setShown] = useState(value);
  const from = useRef(value);
  useEffect(() => {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) { setShown(value); from.current = value; return; }
    const start = performance.now(), initial = from.current;
    let frame = 0;
    const tick = (now: number) => {
      const t = Math.min(1, (now - start) / 500);
      from.current = initial + (value - initial) * (1 - (1 - t) ** 3);
      setShown(from.current);
      if (t < 1) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return <>{shown.toFixed(digits)}</>;
}

function Ring({share}: {share: number | null}) {
  const around = 2 * Math.PI * 34;
  const pass = (share ?? 0) * around;
  return (
    <svg viewBox="0 0 80 80" className="ring" aria-hidden="true">
      <circle cx="40" cy="40" r="34" className="track" />
      {share !== null && <circle cx="40" cy="40" r="34" className="fail" />}
      <circle cx="40" cy="40" r="34" className="pass" style={{strokeDasharray: pass + " " + around}} />
    </svg>
  );
}

export function Hud({line, events, verdicts}: {line: Line; events: GatewayEvent[]; verdicts: number[]}) {
  const inspected = line.accepted + line.rejected;
  const share = inspected ? line.accepted / inspected : null;
  const span = verdicts.length > 1 ? verdicts[verdicts.length - 1] - verdicts[0] : 0;
  const rate = span ? (verdicts.length - 1) * 60000 / span : null;
  const feed = events.filter(e => e.kind === "verdict" || e.kind === "batch_outcome" || e.kind === "batch_resumed" ||
    e.kind === "fault" || e.kind.startsWith("station_s") && e.kind !== "station_stage" || e.kind === "station_awake").slice(-4).reverse();
  const describe = (e: (typeof feed)[number]) =>
    e.kind === "verdict" ? "Part " + e.part_id + (e.data.verdict === "PASS" ? " passed" : " failed") :
    e.kind === "batch_outcome" ? "Batch " + String(e.data.outcome).toLowerCase() :
    e.kind === "batch_resumed" ? "Batch continued at part " + e.data.next_part :
    e.kind === "fault" ? "Fault: " + e.data.code :
    e.kind === "station_sleep" ? "B went to sleep" : e.kind === "station_awake" ? "B woke up" : e.kind.replaceAll("_", " ");
  return (
    <>
      <section className="hud figures" aria-label="Batch figures">
        <div className="yield">
          <Ring share={share} />
          <b>{share === null ? "—" : <><Count value={share * 100} />%</>}</b>
          <span>passed</span>
        </div>
        <dl>
          <div><dt>Inspected</dt><dd><Count value={inspected} /></dd></div>
          <div><dt>Parts / min</dt><dd>{rate === null ? "—" : <Count value={rate} digits={1} />}</dd></div>
          <div><dt>Queue</dt><dd className="cells">
            {Array.from({length: line.capacity}, (_, i) => <i key={i} data-on={i < line.parts.filter(p => p.place === "queue").length} />)}
          </dd></div>
        </dl>
      </section>
      <ol className="hud feed" aria-live="off">
        {feed.map(e => <li key={e.event_seq} data-tone={e.data.verdict === "FAIL" || e.kind === "fault" ? "bad" : e.data.verdict === "PASS" ? "ok" : ""}>
          <time>{(e.at_ms / 1000).toFixed(1)} s</time>{describe(e)}</li>)}
      </ol>
    </>
  );
}
