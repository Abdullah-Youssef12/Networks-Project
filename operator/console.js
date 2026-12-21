"use strict";

const byId = id => document.getElementById(id);
const label = (id, value) => { byId(id).textContent = value; };
const actions = ["start", "pause", "resume", "stop"];
const terminal = new Set(["completed", "failed", "rejected"]);
let snapshot;
let mqttClient;
let lastMqtt = 0;

function useMqtt() {
  return byId("transport").value === "MQTT";
}

function mqttReady() {
  return mqttClient?.isConnected() && Date.now() - lastMqtt < 3000;
}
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
  const allowed = live && (!useMqtt() || mqttReady());
  const busy = !snapshot || snapshot.phase || pending;
  const running = snapshot?.benchmark?.state === "Running";
  const canSwitch = live && !busy && snapshot.state === "Idle" && !running;
  for (const mode of ["production", "benchmark"]) {
    byId(mode).disabled = !canSwitch || snapshot?.mode === mode;
  }
  for (const control of byId("test-settings").elements) {
    control.disabled = running || !live || !Object.values(snapshot.devices).every(device => device.connected);
  }
  if (useMqtt() && mqttClient?.isConnected()) {
    label("broker-state", mqttReady() ? "MQTT connected" : "Waiting for MQTT status");
  }
  label("live", live ? "Live" : lastSnapshot ? "Stale · reconnecting" : "Connecting");
  byId("live").classList.toggle("pass", live);
  updateDevices(live);
  byId("transport").disabled = !!pending;
  byId("start").disabled = !allowed || !!busy || !snapshot.ready;
  byId("pause").disabled = !allowed || !!busy || snapshot.state !== "Running";
  byId("resume").disabled = !allowed || !!busy || snapshot.state !== "Paused";
  byId("stop").disabled = !allowed || !snapshot || ["Stopping", "Recovering"].includes(snapshot.phase);
}

function updateDevices(live) {
  const elapsed = Math.max(0, Date.now() - lastSnapshot);
  for (const [board, name] of [["A", "production"], ["B", "inspection"]]) {
    const device = live ? snapshot.devices[board] : null;
    const status = byId(name + "-link");
    status.textContent = device ? (device.connected ? "Connected" : "Disconnected") : "Unknown";
    status.classList.toggle("pass", device?.connected === true);
    status.classList.toggle("fail", device?.connected === false);
    const age = device?.heartbeat_age_ms;
    let heartbeat = "Heartbeat unavailable";
    if (device && !device.connected) heartbeat = "No active heartbeat";
    else if (Number.isFinite(age)) heartbeat = "Last heartbeat " + ((age + elapsed) / 1000).toFixed(1) + " s ago";
    label(name + "-heartbeat", heartbeat);
  }
}

function jobLabel(partId) {
  return "Job " + String(partId).padStart(3, "0") + " · Part " + partId;
}

function rows(id, entries, empty) {
  const body = byId(id);
  const expanded = new Set([...body.querySelectorAll("details[open]")].map(node => node.dataset.ref));
  if (!entries.length) {
    const row = document.createElement("tr");
    const cell = row.insertCell();
    cell.colSpan = 4;
    cell.className = "empty";
    cell.textContent = empty;
    body.replaceChildren(row);
    return;
  }
  body.replaceChildren(...entries.map(entry => {
    const row = document.createElement("tr");
    for (const cell of entry) {
      const td = document.createElement("td");
      if (Array.isArray(cell)) {
        const [referenceId, title, isJob] = cell;
        td.textContent = title || (referenceId ? referenceId.slice(0, 12) : "—");
        if (referenceId && isJob) {
          const detail = document.createElement("details");
          detail.dataset.ref = title + " " + referenceId;
          detail.open = expanded.has(detail.dataset.ref);
          const summary = document.createElement("summary");
          summary.textContent = "Full job ID";
          const identifier = document.createElement("small");
          identifier.textContent = referenceId;
          detail.append(summary, identifier);
          td.append(detail);
        } else if (referenceId && title) {
          const reference = document.createElement("small");
          reference.textContent = referenceId.slice(0, 12);
          td.append(reference);
        }
        td.title = referenceId || "";
        td.className = title ? "" : "identifier";
      } else {
        td.textContent = cell ?? "—";
        if (cell === "PASS" || cell === "FAIL") td.className = cell === "PASS" ? "pass" : "fail";
      }
      row.append(td);
    }
    return row;
  }));
}

function setNotice(text = "", alert = false) {
  const notice = byId("notice");
  notice.hidden = !text;
  notice.dataset.alert = String(alert);
  label("notice", text);
}

function activityRows(data) {
  const groups = new Map();
  const operations = new Map(data.commands.map(command => [command.cmd_id, command.action]));
  for (const event of data.recent_events) {
    const id = event.job_id || event.cmd_id;
    if (!id) continue;
    const key = (event.device || "Operator") + ":" + id;
    if (event.kind === "request_sent") {
      operations.set(key, event.data.operation);
      continue;
    }
    if (event.kind === "stale_message" && event.job_id && event.data.message_type === "done") {
      groups.set("stale:" + event.event_seq, [
        [id, event.device + " · Inspect · " + jobLabel(event.part_id), true], "", "",
        "Ignored stale result · " + event.data.reason,
      ]);
      continue;
    }
    if (event.kind !== "station_stage" && event.kind !== "operator_stage") continue;
    const name = event.job_id ? "Inspect · " + jobLabel(event.part_id) :
      operations.get(key) || operations.get(id) || "Command";
    const source = event.device || "Operator";
    const group = groups.get(key) || [[id, source + " · " + name, Boolean(event.job_id)], "", "", ""];
    const at = (event.at_ms / 1000).toFixed(3) + " s";
    if (event.stage === "delivered") group[1] = at;
    else if (event.stage === "accepted") group[2] = at;
    else if (terminal.has(event.stage)) {
      group[3] = event.data.result?.verdict || event.data.error?.code ||
        event.data.error || event.stage;
    }
    groups.delete(key);
    groups.set(key, group);
  }
  return [...groups.values()].reverse();
}

function render(data) {
  snapshot = data;
  renderBenchmark(data);
  label("state", data.phase || data.state);
  byId("state").dataset.state = data.state;
  label("depth", data.queue.depth + " / " + data.queue.capacity);
  byId("queue").max = data.queue.capacity;
  byId("queue").value = data.queue.depth;
  label("active", data.queue.active_job_id ? "One inspection in flight" : "");
  if (data.fault) setNotice("Fault · " + data.fault, true);
  else if (byId("notice").textContent.startsWith("Fault ·")) setNotice();
  const batch = data.batch;
  const inspected = (batch?.accepted || 0) + (batch?.rejected || 0);
  label("batch", batch ? batch.batch_id.slice(0, 12) : "No active batch");
  byId("batch").title = batch?.batch_id || "";
  label("outcome", batch ? batch.outcome || "In progress" : "");
  byId("outcome").dataset.outcome = batch?.outcome || "";
  label("produced", batch?.produced || 0);
  label("inspected", inspected + " / " + (batch?.settings.target || 0));
  label("accepted", batch?.accepted || 0);
  label("rejected", batch?.rejected || 0);
  byId("progress").max = batch?.settings.target || 1;
  byId("progress").value = inspected;
  const eventKey = data.gateway_id + ":" + data.event_seq;
  const batchKey = JSON.stringify(batch?.parts || []);
  if (lastBatchKey !== batchKey) {
    lastBatchKey = batchKey;
    rows("parts", (batch?.parts || []).map(part => [
      part.part_id, part.job_id ? [part.job_id, jobLabel(part.part_id), true] : "—", part.stage, part.verdict
    ]), "No parts yet");
  }
  if (lastEventKey !== eventKey) {
    lastEventKey = eventKey;
    rows("activity", activityRows(data), "No messages yet");
  }
  if (pending && pending.gateway_id !== data.gateway_id) {
    setNotice("Gateway restarted. Previous command outcome is unknown.", true);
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
  if (!snapshot?.fault) {
    setNotice(status.action + " · " + status.stage + (status.error ? " · " + status.error : ""), !!status.error);
  }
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
  const useBroker = useMqtt();
  pending = body;
  if (!snapshot.fault) setNotice(action + " · sending");
  updateButtons();
  for (let attempt = 0; attempt < 3 && pending?.cmd_id === cmd_id; attempt++) {
    try {
      if (useBroker) {
        if (!mqttReady()) {
          pending = null;
          setNotice("MQTT disconnected. Check command status before retrying.", true);
          break;
        }
        mqttClient.send("mct431/operator/command", JSON.stringify(body), 1, false);
        await new Promise(resolve => setTimeout(resolve, 1000));
        const known = snapshot.commands.find(command => command.cmd_id === cmd_id);
        if (known) {
          report(known);
          break;
        }
        if (attempt === 2) {
          pending = null;
          setNotice("MQTT command timed out", true);
        }
        continue;
      }
      const response = await fetch("/api/commands", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body), signal: AbortSignal.timeout(3000)
      });
      const status = await response.json();
      if (status.cmd_id) report(status);
      else if (pending?.cmd_id === cmd_id) {
        setNotice(status.error.detail || status.error.code, true);
        pending = null;
      }
      break;
    } catch {
      if (pending?.cmd_id === cmd_id && !snapshot?.fault) setNotice(action + " · checking gateway status");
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

byId("transport").onchange = () => {
  byId("login").hidden = !useMqtt() || !!mqttClient?.isConnected();
  byId("broker-state").hidden = !useMqtt();
  updateButtons();
};

byId("login").onsubmit = event => {
  event.preventDefault();
  if (!window.Paho || !snapshot?.mqtt) {
    label("broker-state", "MQTT unavailable. Check broker and gateway setup.");
    return;
  }
  const id = "op-" + crypto.getRandomValues(new Uint32Array(2)).join("-");
  const client = new Paho.Client(location.hostname, 9002, "/mqtt", id);
  mqttClient = client;
  lastMqtt = 0;
  const offline = () => {
    byId("login").hidden = !useMqtt();
    label("broker-state", "MQTT disconnected. Check credentials and broker.");
  };
  client.onConnectionLost = offline;
  client.onMessageArrived = message => {
    const data = JSON.parse(message.payloadString);
    if (data.type === "snapshot" && data.gateway_id === snapshot?.gateway_id) {
      lastMqtt = Date.now();
      if (useMqtt() && data.event_seq >= snapshot.event_seq) render(data);
    } else if (data.cmd_id && terminal.has(data.stage)) {
      report(data);
    }
  };
  client.connect({
    userName: "operator", password: byId("credential").value, timeout: 5,
    onSuccess: () => {
      byId("login").hidden = true;
      client.subscribe("mct431/operator/status");
      client.subscribe("mct431/operator/ack", {qos: 1});
    },
    onFailure: offline
  });
  byId("credential").value = "";
};

async function experiment(action, args = {}) {
  try {
    const response = await fetch("/api/benchmark", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({gateway_id: snapshot.gateway_id, action, ...args})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error.detail || data.error.code);
    setNotice();
  } catch (error) {
    setNotice(error.message, true);
  }
}

for (const mode of ["production", "benchmark"]) byId(mode).onclick = () => experiment(mode);
byId("test-settings").onsubmit = event => {
  event.preventDefault();
  const args = Object.fromEntries(new FormData(event.target));
  experiment(event.submitter.value, {...args, size: Number(args.size), rate: Number(args.rate)});
};

function renderBenchmark(data) {
  const active = data.mode === "benchmark";
  byId("production-content").hidden = active;
  byId("experiments").hidden = !active;
  for (const mode of ["production", "benchmark"]) {
    byId(mode).setAttribute("aria-pressed", String(mode === data.mode));
  }
  const test = data.benchmark || {};
  label("source", test.simulated ? "Simulator" : "ESP32 stations");
  if (!active) return;
  label("state", test.state);
  label("run-state", test.error || test.state);
  label("suite", test.suite ? "Suite " + test.suite : "");
  byId("export").hidden = !test.results?.length;
  const m = test.metrics;
  if (!m) {
    label("run-name", "Ready for a test");
    byId("measurements").replaceChildren();
    byId("comparison").replaceChildren();
    byId("run-progress").value = 0;
    return;
  }
  const title = row => row.protocol.toUpperCase() + " · " + row.size + " B · " + row.rate + " Hz · " + row.kind;
  label("run-name", "Run " + test.run + " / " + test.total + " · " + title(m));
  byId("run-progress").value = (test.run - 1 + m.sent / 500) / test.total;
  const fields = [["Sent", m.sent], ["Valid", m.valid], ["Rate (Hz)", m.achieved_hz],
    ["Goodput (B/s)", m.goodput_Bps], ["Mean (ms)", m.mean_ms], ["P95 (ms)", m.p95_ms],
    ["Jitter (ms)", m.jitter_ms], ["Success (%)", m.success_pct], ["Missing", m.missing],
    ["Duplicates", m.duplicates], ["Corrupt", m.corrupt], ["Late", m.late]];
  byId("measurements").replaceChildren(...fields.map(([name, value]) => {
    const item = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = name;
    const detail = document.createElement("dd");
    detail.textContent = value == null ? "—" : Number(value.toFixed(2));
    item.append(term, detail);
    return item;
  }));
  const results = test.results || [];
  byId("comparison").replaceChildren(...results.map(row => {
    const item = document.createElement("div");
    const bar = document.createElement("progress");
    bar.max = Math.max(1, ...results.map(result => result.p95_ms));
    bar.value = row.p95_ms;
    const value = document.createElement("strong");
    value.textContent = row.p95_ms.toFixed(2);
    item.append(title(row), bar, value);
    return item;
  }));
}
