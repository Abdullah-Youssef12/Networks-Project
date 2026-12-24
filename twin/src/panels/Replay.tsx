import {useEffect, useState} from "react";
import {close, events, list, open, openFile, Recorded, save, seek, setSpeed, toggle, useReplay} from "../live/replay";
import {setNotice, useLive} from "../live/store";

/** The list of finished batches in the side panel. */
export function Batches({shown, done}: {shown: boolean; done: () => void}) {
  const [batches, setBatches] = useState<Recorded[]>([]);
  const outcome = useLive(state => state.snapshot?.batch?.outcome);
  useEffect(() => { if (shown) list().then(setBatches).catch(() => setBatches([])); }, [shown, outcome]);
  const play = async (record: Recorded) => {
    try {
      open("recorded", "Batch " + record.batch_id.slice(0, 8), record.batch_id, await events(record.batch_id));
      done();
    } catch (error) {
      setNotice((error as Error).message, true);
    }
  };
  return (
    <>
      <p className="note">Finished batches since the gateway started. Playing one does not touch the line.</p>
      <ul className="batches">
        {[...batches].reverse().map(b => (
          <li key={b.batch_id}>
            <span><b>{b.batch_id.slice(0, 8)}</b><small data-outcome={b.outcome}>{b.outcome}</small></span>
            <span className="note">{b.settings.target} parts · {b.accepted} pass · {b.rejected} fail · {((b.ended_ms - b.started_ms) / 1000).toFixed(1)} s</span>
            <span className="buttons">
              <button type="button" className="primary" onClick={() => play(b)}>Replay</button>
              <button type="button" onClick={() => save(b.batch_id)}>Save file</button>
            </span>
          </li>
        ))}
        {!batches.length && <li className="note">Finish a batch and it appears here.</li>}
      </ul>
      <label>Open a saved batch<input type="file" accept=".json" onChange={event => {
        const file = event.target.files?.[0];
        if (file) openFile(file).then(done);
        event.target.value = "";
      }} /></label>
    </>
  );
}

/** Takes the place of the batch controls while something is playing. */
export function Player() {
  const play = useReplay(state => state.play);
  if (!play) return null;
  const seconds = (ms: number) => (ms / 1000).toFixed(1) + " s";
  return (
    <section className="dock player" aria-label="Playback">
      <strong className="badge" data-source={play.source}>{play.source === "prediction" ? "Prediction" : "Replay"}</strong>
      <span className="note">{play.source === "prediction" ? "Simulated from the settings. Nothing is running." : play.title + " · recorded, not live"}</span>
      <button type="button" className="primary" onClick={toggle}>{play.playing ? "Pause" : "Play"}</button>
      <input type="range" aria-label="Position" min={play.start} max={play.end} step={10} value={play.at}
        onChange={event => seek(Number(event.target.value))} />
      <span className="time">{seconds(play.at - play.start)} / {seconds(play.end - play.start)}</span>
      <label>Speed<select value={play.speed} onChange={event => setSpeed(Number(event.target.value))}>
        {[0.5, 1, 2, 4, 8].map(s => <option key={s} value={s}>{s}×</option>)}
      </select></label>
      <button type="button" onClick={close}>Back to live</button>
    </section>
  );
}
