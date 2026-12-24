// Milestone 2 Benchmarking: the same tests and figures, with the comparison drawn as moving bars.
import {experiment} from "../live/link";
import {useLive} from "../live/store";

const title = (row: any) => row.protocol.toUpperCase() + " · " + row.size + " B · " + row.rate + " Hz · " + row.kind;

export function Bench() {
  const {snapshot, live} = useLive();
  if (!snapshot || snapshot.mode !== "benchmark") return null;
  const test = snapshot.benchmark || {};
  const m = test.metrics;
  const running = test.state === "Running";
  const disabled = running || !live || !Object.values(snapshot.devices).every(d => d.connected);
  const results: any[] = test.results || [];
  const longest = Math.max(1, ...results.map(r => r.p95_ms));
  const fields: [string, number | null][] = !m ? [] : [["Sent", m.sent], ["Valid", m.valid], ["Rate (Hz)", m.achieved_hz],
    ["Goodput (B/s)", m.goodput_Bps], ["Mean (ms)", m.mean_ms], ["P95 (ms)", m.p95_ms], ["Jitter (ms)", m.jitter_ms],
    ["Success (%)", m.success_pct], ["Missing", m.missing], ["Duplicates", m.duplicates], ["Corrupt", m.corrupt], ["Late", m.late]];
  return (
    <section id="experiments" className="bench" aria-label="Benchmarking">
      <form className="card" onSubmit={event => {
        event.preventDefault();
        const submitter = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement;
        const args = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
        experiment(submitter.value, {...args, size: Number(args.size), rate: Number(args.rate)});
      }}>
        <h2>Benchmark settings</h2>
        <p className="note">{test.simulated ? "Simulated stations" : "Real ESP32 boards"}</p>
        <fieldset disabled={disabled} className="stack">
          <label>Protocol<select name="protocol">
            <option value="serial">USB serial</option><option value="tcp">TCP</option><option value="udp">UDP</option>
            <option value="mqtt0">MQTT QoS 0</option><option value="mqtt1">MQTT QoS 1</option><option value="modbus">Modbus TCP</option>
          </select></label>
          <label>Payload (bytes)<select name="size"><option>16</option><option>64</option><option>128</option></select></label>
          <label>Rate (msg/s)<select name="rate"><option>10</option><option>50</option></select></label>
          <label>Test type<select name="kind"><option value="normal">Normal</option><option value="fault">Controlled faults</option></select></label>
          <div className="buttons"><button type="submit" value="single" className="primary">Run once</button><button type="submit" value="matrix">Full matrix</button></div>
        </fieldset>
        <p className="note">500 records per run. Full matrix runs all 216 tests with three repetitions per condition.</p>
      </form>
      <div className="card">
        <div className="head"><h2 id="run-state">{test.error || test.state}</h2>
          {!!results.length && <a id="export" href="/benchmark.csv" download>Export CSV</a>}</div>
        <p id="run-name">{m ? "Run " + test.run + " / " + test.total + " · " + title(m) : "Ready for a test"}</p>
        <progress id="run-progress" aria-label="Suite progress" max={1} value={m ? (test.run - 1 + m.sent / 500) / test.total : 0} />
        {running && <div className="stream" aria-hidden="true">{Array.from({length: 9}, (_, i) => <i key={i} style={{animationDelay: i * 0.13 + "s"}} />)}</div>}
        <dl id="measurements" className="tiles">
          {fields.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value == null ? "—" : Number(value.toFixed(2))}</dd></div>)}
        </dl>
        {test.suite && <small>Suite {test.suite}</small>}
      </div>
      <div className="card wide">
        <h2>Recent runs · P95 round-trip time (ms)</h2>
        <div id="comparison">
          {results.map((row, i) => <div key={i}><span>{title(row)}</span><i style={{width: row.p95_ms / longest * 100 + "%"}} /><b>{row.p95_ms.toFixed(2)}</b></div>)}
          {!results.length && <p className="note">Finished runs are compared here.</p>}
        </div>
      </div>
    </section>
  );
}
