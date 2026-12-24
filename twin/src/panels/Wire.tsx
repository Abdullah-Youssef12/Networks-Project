// What an eavesdropper sees, beside what the gateway reads after decrypting.
import {useLive} from "../live/store";

export function Wire() {
  const snapshot = useLive(state => state.snapshot);
  if (!snapshot) return null;
  const {station} = snapshot;
  return (
    <aside className="wire" aria-label="What travels on the network">
      <h2>What travels on the network</h2>
      <p className="note">{!snapshot.devices.B.connected ? "Board B is offline. These are its last messages." :
        station.path === "relay" ? "Two separate networks, joined only through the tunnel." : "Board B is on the main network: direct TCP."}
        {station.rtt_ms ? " Last reply " + station.rtt_ms + " ms." : ""}</p>
      {(["tx", "rx"] as const).map(direction => {
        const item = station.sample[direction];
        return item && (
          <section key={direction}>
            <h3>{direction === "tx" ? "Gateway to B" : "B to gateway"} · {item.type} · {item.size} bytes</h3>
            <p className="label">On the wire{station.encrypted ? " (AES-256-GCM)" : ""}</p>
            <pre>{item.wire.match(/../g)?.slice(0, 48).join(" ")} …</pre>
            <p className="label">After decrypting</p>
            <pre className="open">{JSON.stringify(item.plain, null, 1)}</pre>
          </section>
        );
      })}
    </aside>
  );
}
