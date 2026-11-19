"use strict";

const byId = id => document.getElementById(id);
const label = (id, value) => { byId(id).textContent = value; };
const actions = ["start", "pause", "resume", "stop"];
const terminal = new Set(["completed", "failed", "rejected"]);
let snapshot;
let socket;
let lastSnapshot = 0;
let connectedAt = 0;
let pending = null;
let lastBatchKey = "";
let lastEventKey = "";

function isLive() {
  return socket?.readyState === WebSocket.OPEN && Date.now() - lastSnapshot < 3000;
}

function updateButtons() {
  const live = isLive();
  const busy = !snapshot || snapshot.phase || pending;
  label("live", live ? "Live" : lastSnapshot ? "Stale · reconnecting" : "Connecting");
  byId("live").classList.toggle("good", live);
  byId("start").disabled = !live || !!busy || !snapshot.ready;
  byId("pause").disabled = !live || !!busy || snapshot.state !== "Running";
  byId("resume").disabled = !live || !!busy || snapshot.state !== "Paused";
  byId("stop").disabled = !live || !snapshot || ["Stopping", "Recovering"].includes(snapshot.phase);
}

function rows(id, entries) {
  byId(id).replaceChildren(...entries.map(entry => {
    const row = document.createElement("tr");
    for (const cell of entry) {
      const td = document.createElement("td");
      if (Array.isArray(cell)) {
        td.textContent = cell[0] ? cell[0].slice(0, 12) : "—";
        td.title = cell[0] || "";
        td.dataset.ref = "";
      } else {
        td.textContent = cell ?? "—";
        if (cell === "PASS" || cell === "FAIL") td.className = cell === "PASS" ? "good" : "bad";
      }
      row.append(td);
    }
    return row;
  }));
}

function render(data) {
  snapshot = data;
  label("state", data.state);
  label("phase", data.phase || (data.ready ? "Ready" : ""));
  for (const board of ["A", "B"]) {
    const online = data.devices[board].connected;
    label("device" + board, online ? "Online" : "Offline");
    byId("device" + board).classList.toggle("good", online);
  }
  label("queue", data.queue.depth + " / " + data.queue.capacity);
  label("active", data.queue.active_job_id ? "One inspection in flight" : "No active inspection");
  byId("fault").hidden = !data.fault;
  label("fault", data.fault ? "Fault · " + data.fault : "");
  const batch = data.batch;
  const inspected = (batch?.accepted || 0) + (batch?.rejected || 0);
  label("outcome", batch ? batch.outcome || "In progress" : "No batch");
  label("produced", batch?.produced || 0);
  label("passed", batch?.accepted || 0);
  label("failed", batch?.rejected || 0);
  byId("progress").max = batch?.settings.target || 1;
  byId("progress").value = inspected;
  label("progressText", batch ? inspected + " of " + batch.settings.target + " inspected" : "0 inspected");
  const eventKey = data.gateway_id + ":" + data.event_seq;
  const batchKey = JSON.stringify(batch?.parts || []);
  if (lastBatchKey !== batchKey) {
    lastBatchKey = batchKey;
    rows("parts", (batch?.parts || []).map(p => [p.part_id, p.stage, p.verdict, [p.job_id]]));
  }
  if (lastEventKey !== eventKey) {
    lastEventKey = eventKey;
    const visible = data.recent_events.filter(e => e.kind !== "request_sent").slice(-60).reverse();
    rows("events", visible.map(e => [
      (e.at_ms / 1000).toFixed(2) + " s",
      e.device || (e.kind === "operator_stage" ? "Operator" : "Gateway"),
      e.kind.replaceAll("_", " "), e.stage,
      [e.job_id || e.cmd_id || e.batch_id],
      e.data.code || e.data.verdict || e.data.result?.verdict ||
        e.data.error?.code || e.data.error || e.data.outcome || e.data.reason,
    ]));
  }
  if (pending && pending.gateway_id !== data.gateway_id) {
    label("notice", "The gateway restarted. Previous command outcome is unknown.");
    pending = null;
  }
  if (pending) {
    const status = data.commands.find(command => command.cmd_id === pending.cmd_id);
    if (status) report(status);
  }
  updateButtons();
}

function report(status) {
  if (pending?.cmd_id !== status.cmd_id) return;
  label("notice", status.action + " · " + status.stage + (status.error ? " · " + status.error : ""));
  if (terminal.has(status.stage)) pending = null;
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss:" : "ws:";
  socket = new WebSocket(scheme + "//" + location.host + "/ws");
  socket.onopen = () => { connectedAt = Date.now(); };
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.type === "snapshot") {
      lastSnapshot = Date.now();
      render(message);
    } else if (message.kind === "operator_stage" && pending?.cmd_id === message.cmd_id && terminal.has(message.stage)) {
      report({cmd_id: message.cmd_id, action: pending.action, stage: message.stage, error: message.data.error});
    }
  };
  socket.onclose = () => { updateButtons(); setTimeout(connect, 750); };
  socket.onerror = () => socket.close();
}

async function send(action, settings) {
  if (!isLive() || !snapshot || (pending && action !== "stop")) return;
  // getRandomValues also works over HTTP on the offline project LAN.
  const cmd_id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, "0")).join("");
  const body = {gateway_id: snapshot.gateway_id, cmd_id, action, ...(settings ? {settings} : {})};
  pending = body;
  label("notice", action + " · sending");
  updateButtons();
  for (let attempt = 0; attempt < 3 && pending?.cmd_id === cmd_id; attempt++) {
    try {
      const response = await fetch("/api/commands", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body), signal: AbortSignal.timeout(3000)
      });
      const status = await response.json();
      if (status.cmd_id) report(status);
      else if (pending?.cmd_id === cmd_id) {
        label("notice", status.error.detail || status.error.code);
        pending = null;
      }
      break;
    } catch {
      if (pending?.cmd_id === cmd_id) label("notice", action + " · checking gateway status");
      try {
        const response = await fetch("/api/commands/" + cmd_id, {signal: AbortSignal.timeout(3000)});
        if (response.ok) {
          report(await response.json());
          break;
        }
      } catch { /* Retry the identical command only while the gateway instance matches. */ }
      if (!isLive() || snapshot.gateway_id !== body.gateway_id) break;
    }
  }
  updateButtons();
}

byId("settings").addEventListener("submit", event => {
  event.preventDefault();
  const settings = Object.fromEntries(Array.from(new FormData(event.target), ([key, value]) => [key, Number(value)]));
  send("start", settings);
});
for (const action of actions.slice(1)) byId(action).addEventListener("click", () => send(action));
setInterval(() => {
  if (socket?.readyState === WebSocket.OPEN && Date.now() - Math.max(connectedAt, lastSnapshot) >= 3000) {
    socket.close();
  }
  updateButtons();
}, 300);
connect();
