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
  byId("live").dataset.stale = String(!live && !!lastSnapshot);
  updateDevices(live);
  updateStationControls(live);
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
    const sleeping = board === "B" && live ? snapshot.station.sleeping : null;
    let tone = "off", text = "Unknown", heartbeat = "No heartbeat";
    if (sleeping) {
      tone = "hold";
      text = "Asleep";
      heartbeat = "Planned: " + sleepReason[sleeping.reason];
    } else if (device) {
      tone = device.connected ? "ok" : "bad";
      text = device.connected ? "Connected" : "Disconnected";
      const age = device.heartbeat_age_ms;
      if (device.connected && Number.isFinite(age)) heartbeat = "Heartbeat " + ((age + elapsed) / 1000).toFixed(1) + " s ago";
    }
    label(name + "-link", text);
    label(name + "-heartbeat", heartbeat);
    byId("lamp-" + board.toLowerCase()).dataset.tone = tone;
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
        td.textContent = title || (referenceId ? referenceId.slice(0, 8) : "—");
        if (referenceId && isJob) {
          const detail = document.createElement("details");
          detail.dataset.ref = title + " " + referenceId;
          detail.open = expanded.has(detail.dataset.ref);
          const summary = document.createElement("summary");
          summary.textContent = "Full ID";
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
      } else if (cell instanceof Node) {
        td.append(cell);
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
  const held = data.batch?.suspended ? " · waiting for the station, the batch will continue" : "";
  if (data.fault) setNotice("Fault · " + data.fault + held, true);
  else if (byId("notice").textContent.startsWith("Fault ·")) setNotice();
  const batch = data.batch;
  const inspected = (batch?.accepted || 0) + (batch?.rejected || 0);
  label("batch", batch ? "Batch " + batch.batch_id.slice(0, 8) : "No active batch");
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
      partButton(part.part_id), part.stage, part.verdict, part.job_id ? [part.job_id, "", true] : "—"
    ]), "Start a batch to see its parts");
  }
  if (lastEventKey !== eventKey) {
    lastEventKey = eventKey;
    rows("activity", activityRows(data), "Messages appear here");
  }
  collectTimes(data);
  renderLine(data);
  renderStation(data);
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
queueMicrotask(connect);  // after the constants below exist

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
  label("source", test.simulated ? "Simulated stations" : "Real ESP32 boards");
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

// ---- the line: parts are real records, placed where the gateway says they are

const sleepReason = {sensor: "sensor failure", inactivity: "nothing to do", network: "network drop"};
const tokens = new Map();
const times = new Map();
let shownBatch = "";

function partButton(partId) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = partId;
  button.setAttribute("aria-label", "Details of part " + partId);
  button.onclick = () => showPart(partId);
  return button;
}

function collectTimes(data) {
  const batch = data.batch?.batch_id || "";
  if (batch !== shownBatch) {
    shownBatch = batch;
    times.clear();
    tokens.forEach(token => token.remove());
    tokens.clear();
  }
  for (const event of data.recent_events) {
    if (!event.part_id || event.batch_id !== batch) continue;
    const record = times.get(event.part_id) || {};
    if (event.kind === "part_stage" && event.stage === "delivered") record.arrived ??= event.at_ms;
    if (event.kind === "station_stage" && event.device === "B") record[event.stage] ??= event.at_ms;
    if (event.kind === "verdict") record.verdict ??= event.at_ms;
    times.set(event.part_id, record);
  }
}

function showPart(partId) {
  const part = snapshot?.batch?.parts.find(item => item.part_id === partId);
  if (!part) return;
  const record = times.get(partId) || {};
  const at = value => value === undefined ? "Not yet" : (value / 1000).toFixed(3) + " s";
  label("part-title", "Part " + partId);
  fill("part-facts", [["Job ID", part.job_id || "None"], ["Stage", part.stage], ["Verdict", part.verdict || "Not yet"],
    ["Reached the gateway", at(record.arrived)], ["Delivered to B", at(record.delivered)],
    ["Accepted by B", at(record.accepted)], ["Verdict received", at(record.verdict)]]);
  if (!byId("part-dialog").open) byId("part-dialog").showModal();
}

function fill(id, fields) {
  byId(id).replaceChildren(...fields.map(([name, value]) => {
    const item = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = name;
    detail.textContent = value;
    item.append(term, detail);
    return item;
  }));
}

function placeFor(part, waiting, activeJob) {
  if (part.verdict) return part.verdict === "PASS" ? "pass" : "fail";
  if (part.job_id === activeJob && part.stage === "inspecting") return "inspect";
  if (part.stage === "waiting" && waiting.includes(part.part_id)) return "queue";
  return null;  // cancelled and overflowed parts are listed in the table only
}

function renderLine(data) {
  const parts = data.batch?.parts || [];
  const waiting = data.queue.waiting_part_ids;
  const line = byId("line");
  const origin = line.getBoundingClientRect();
  if (!origin.width) return;
  const bins = {pass: [], fail: []};
  for (const part of parts) if (part.verdict) bins[part.verdict === "PASS" ? "pass" : "fail"].push(part.part_id);
  const seen = new Set();
  for (const part of parts) {
    const place = placeFor(part, waiting, data.queue.active_job_id);
    if (!place) continue;
    let anchor, offset = 0;
    if (place === "queue") anchor = line.querySelector('[data-slot="' + waiting.indexOf(part.part_id) + '"]');
    else if (place === "inspect") anchor = byId("at-b");
    else {
      anchor = byId("at-" + place);
      const newest = bins[place].length - 1 - bins[place].indexOf(part.part_id);
      const room = Math.floor((anchor.getBoundingClientRect().width - 34) / 38) + 1;
      if (newest >= room) continue;
      offset = newest * 38;
    }
    if (!anchor) continue;
    seen.add(part.part_id);
    const box = anchor.getBoundingClientRect();
    const size = place === "pass" || place === "fail" ? 34 : 44;
    const x = box.left - origin.left + (size === 34 ? offset : (box.width - size) / 2);
    const y = box.top - origin.top + (box.height - size) / 2;
    let token = tokens.get(part.part_id);
    if (!token) {
      token = partButton(part.part_id);
      token.className = "token";
      // Appear at station A, then travel to where the part really is.
      const from = byId("at-a").getBoundingClientRect();
      token.style.transform = "translate(" + (from.left - origin.left) + "px," + (from.top - origin.top) + "px)";
      byId("tokens").append(token);
      tokens.set(part.part_id, token);
      token.getBoundingClientRect();
    }
    token.dataset.at = place;
    token.style.transform = "translate(" + x + "px," + y + "px)";
    token.setAttribute("aria-label", "Part " + part.part_id + ", " + (part.verdict || part.stage));
  }
  for (const [id, token] of tokens) {
    if (!seen.has(id)) {
      token.remove();
      tokens.delete(id);
    }
  }
}

window.addEventListener("resize", () => { if (snapshot) renderLine(snapshot); });

// ---- board B: power, network path, encryption and updates

function tag(id, text, tone = "") {
  const element = byId(id);
  element.textContent = text;
  element.dataset.tone = tone;
}

function renderStation(data) {
  const station = data.station;
  const info = station.info;
  const connected = data.devices.B.connected;
  const sleeping = station.sleeping;
  const sensorBad = info.sensor_ok === false || sleeping?.reason === "sensor";
  let story = "Board B is not connected. It retries, then sleeps and tries again.";
  if (sleeping) {
    tag("b-power", "Asleep", "hold");
    const next = "It checks in again about " + sleeping.wake_s + " s after sleeping.";
    story = sleeping.reason === "sensor"
      ? "Sensor failure. B reported it and went into deep sleep. Repair the sensor, or press BOOT on the board."
      : "Nothing to do, so B is in deep sleep. " + next + " Start batch wakes it.";
  } else if (connected) {
    tag("b-power", sensorBad ? "Sensor failed" : "Awake", sensorBad ? "bad" : "");
    story = data.queue.active_job_id ? "Inspecting a part." :
      station.idle_s ? "Ready. It will sleep after " + station.idle_s + " s with nothing to do." : "Ready. Idle sleep is off.";
  } else {
    tag("b-power", "Not connected", "bad");
  }
  if (station.sensor_request === "clear" && sleeping) story = "Repair sent. B picks it up at its next check-in.";
  if (station.waking && sleeping) story = "Waking B at its next check-in.";
  if (station.desired_path) story = "Switching B to the " + (station.desired_path === "relay" ? "second network" : "main network") + ".";
  label("b-story", story);
  label("fw", info.fw || "—");
  label("rssi", info.rssi === undefined ? "—" : info.rssi + " dBm");
  label("wake-cause", {boot: "Power on", timer: "Sleep timer", button: "BOOT button", restart: "Restart"}[info.wake] || "—");
  label("sleeps", info.sleeps ?? "—");

  const mood = sleeping ? "asleep" : !connected ? "down" : data.queue.active_job_id ? "busy" : "";
  byId("station-b").dataset.mood = mood;
  byId("station-a").dataset.mood = data.devices.A.connected ? "" : "down";
  label("b-job", sleeping ? "Asleep: " + sleepReason[sleeping.reason] : !connected ? "Not connected" :
    station.path === "relay" ? "Inspection · second network" : "Inspection · main network");

  const path = connected ? station.path : null;
  byId("map").dataset.path = path || "off";
  label("b-ip-direct", info.ip || "");
  label("b-ip-relay", info.ip || "");
  tag("cipher", station.encrypted ? "AES-256-GCM encrypted" : "Not encrypted", station.encrypted ? "wire" : "bad");
  label("path-fact", !path ? "Board B is offline" :
    (path === "relay" ? "Two separate networks, joined only through the tunnel." : "Direct TCP on one network.") +
    (station.rtt_ms ? " Last reply took " + station.rtt_ms + " ms." : ""));
  renderSamples(station.sample);
  renderUpdate(station.ota);
  if (document.activeElement !== byId("idle")) byId("idle").value = station.idle_s;
}

let sampleKey = "";
function renderSamples(sample) {
  const key = JSON.stringify(sample);
  if (key === sampleKey) return;
  sampleKey = key;
  byId("samples").replaceChildren(...[["tx", "Gateway to B"], ["rx", "B to gateway"]].flatMap(([direction, title]) => {
    const item = sample[direction];
    if (!item) return [];
    const block = document.createElement("div");
    block.className = "sample";
    const heading = document.createElement("h4");
    heading.textContent = title + " · " + item.type + " · " + item.size + " bytes";
    const wire = document.createElement("pre");
    wire.textContent = item.wire.match(/../g).join(" ") + (item.size * 2 > item.wire.length ? " …" : "");
    const plain = document.createElement("pre");
    plain.className = "open";
    plain.textContent = JSON.stringify(item.plain, null, 1);
    block.append(heading, wire, plain);
    return [block];
  }));
}

let uploadError = "";
function renderUpdate(ota) {
  const bar = byId("ota-progress");
  const active = ["starting", "sending", "verifying", "restarting"].includes(ota.state);
  bar.hidden = !active;
  bar.value = ota.size ? (ota.offset || 0) / ota.size : 0;
  const text = {
    idle: "", starting: "Asking B to prepare its spare slot…",
    sending: "Sending " + ota.version + ": " + Math.round(100 * bar.value) + "%",
    verifying: "B is checking the size and SHA-256…",
    restarting: "Restarting on " + ota.version + ". B keeps it only if it reaches the gateway.",
    done: "Updated from " + ota.previous + " to " + ota.version + ".",
    failed: "Update failed: " + ota.error,
  }[ota.state] || "";
  label("ota-state", uploadError || text);
  byId("ota-state").dataset.tone = uploadError || ota.state === "failed" ? "bad" : ota.state === "done" ? "ok" : "";
}

function updateStationControls(live) {
  if (!snapshot) return;
  const station = snapshot.station;
  const connected = live && snapshot.devices.B.connected;
  const sleeping = live && !!station.sleeping;
  const updating = ["starting", "sending", "verifying", "restarting"].includes(station.ota.state);
  const sensorBad = station.info.sensor_ok === false || station.sleeping?.reason === "sensor";
  const idle = snapshot.state === "Idle" && !snapshot.phase && snapshot.mode === "production";
  byId("sensor-fail").disabled = !connected || updating || sensorBad;
  byId("sensor-clear").disabled = !live || !sensorBad;
  byId("wake").disabled = !sleeping || station.sleeping.reason === "sensor";
  for (const [id, path] of [["path-direct", "direct"], ["path-relay", "relay"]]) {
    const button = byId(id);
    button.setAttribute("aria-pressed", String(connected && station.path === path));
    button.disabled = !connected || !idle || updating || station.path === path || (path === "relay" && !station.relay_url);
    button.title = path === "relay" && !station.relay_url ? "Start the gateway with --relay to use the hotspot" : "";
  }
  byId("ota-send").disabled = !connected || !idle || updating;
}

async function stationRequest(action, value = null) {
  try {
    const response = await fetch("/api/station", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({gateway_id: snapshot.gateway_id, action, value})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error.detail || data.error.code);
    setNotice();
  } catch (error) {
    setNotice(error.message, true);
  }
}

byId("sensor-fail").onclick = () => stationRequest("sensor_fail");
byId("sensor-clear").onclick = () => stationRequest("sensor_clear");
byId("wake").onclick = () => stationRequest("wake");
byId("path-direct").onclick = () => stationRequest("network", "direct");
byId("path-relay").onclick = () => stationRequest("network", "relay");
byId("idle-form").onsubmit = event => {
  event.preventDefault();
  stationRequest("idle_timeout", Number(byId("idle").value));
  byId("idle").blur();
};
byId("ota-form").onsubmit = async event => {
  event.preventDefault();
  uploadError = "";
  const file = byId("ota-file").files[0];
  try {
    const response = await fetch("/api/firmware", {
      method: "POST", body: await file.arrayBuffer(),
      headers: {"Content-Type": "application/octet-stream", "X-Operator-Password": byId("ota-password").value}
    });
    byId("ota-password").value = "";
    if (!response.ok) {
      const data = await response.json();
      throw new Error(data.error.detail || data.error.code);
    }
  } catch (error) {
    uploadError = error.message;
  }
  if (snapshot) renderUpdate(snapshot.station.ota);
};
