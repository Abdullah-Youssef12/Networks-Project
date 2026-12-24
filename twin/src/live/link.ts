// The same requests, retries and stale-data rules as the classic dashboard (operator/console.js).
import {observe} from "../model/demo";
import {collectTimes, setNotice, useLive} from "./store";
import type {Settings, Snapshot} from "./types";

declare const Paho: any;

const terminal = new Set(["completed", "failed", "rejected"]);
let socket: WebSocket | null = null;
let lastSnapshot = 0;
let connectedAt = 0;
let mqtt: any = null;
let lastMqtt = 0;

export const mqttReady = () => !!mqtt?.isConnected() && Date.now() - lastMqtt < 3000;

const isLive = () => socket?.readyState === WebSocket.OPEN && Date.now() - lastSnapshot < 3000;

function report(status: {cmd_id: string; action: string; stage: string; error?: string}) {
  const {pending, snapshot} = useLive.getState();
  if (pending?.cmd_id !== status.cmd_id) return;
  if (!snapshot?.fault) {
    setNotice(status.action + " · " + status.stage + (status.error ? " · " + status.error : ""), !!status.error);
  }
  if (terminal.has(status.stage)) useLive.setState({pending: null});
}

function receive(snapshot: Snapshot) {
  (window as any).snapshot = snapshot;  // read by tools/verify_operator.py
  useLive.setState(current => ({snapshot, live: true, everLive: true, seen: observe(current.seen, snapshot, current.snapshot)}));
  collectTimes(snapshot);
  const {pending} = useLive.getState();
  if (pending && pending.gateway_id !== snapshot.gateway_id) {
    setNotice("Gateway restarted. Previous command outcome is unknown.", true);
    useLive.setState({pending: null});
  }
  const status = snapshot.commands.find(command => command.cmd_id === useLive.getState().pending?.cmd_id);
  if (status) report(status);
}

export function connect() {
  socket = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  socket.onopen = () => { connectedAt = Date.now(); };
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.type === "snapshot") {
      lastSnapshot = Date.now();
      receive(message);
    } else if (message.kind === "operator_stage" && terminal.has(message.stage)) {
      const {pending} = useLive.getState();
      if (pending?.cmd_id === message.cmd_id) {
        report({cmd_id: message.cmd_id, action: pending!.action, stage: message.stage, error: message.data.error});
      }
    }
  };
  socket.onclose = () => { useLive.setState({live: false}); setTimeout(connect, 750); };
  socket.onerror = () => socket?.close();
}

setInterval(() => {
  if (socket?.readyState === WebSocket.OPEN && Date.now() - Math.max(connectedAt, lastSnapshot) >= 3000) {
    socket.close();
  }
  const live = isLive();
  if (live !== useLive.getState().live) useLive.setState({live});
  const {transport, brokerState} = useLive.getState();
  if (transport === "MQTT" && brokerState === "connected" && !mqtt?.isConnected()) {
    useLive.setState({brokerState: "failed"});
  }
}, 300);

const newId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
  byte => byte.toString(16).padStart(2, "0")).join("");

export async function send(action: "start" | "pause" | "resume" | "stop", settings?: Settings) {
  const {snapshot, pending, transport} = useLive.getState();
  if (!isLive() || !snapshot || (pending && action !== "stop")) return;
  const cmd_id = newId();
  const body = {gateway_id: snapshot.gateway_id, cmd_id, action, ...(settings ? {settings} : {})};
  useLive.setState({pending: body});
  if (!snapshot.fault) setNotice(action + " · sending");
  const waiting = () => useLive.getState().pending?.cmd_id === cmd_id;
  for (let attempt = 0; attempt < 3 && waiting(); attempt++) {
    try {
      if (transport === "MQTT") {
        if (!mqttReady()) {
          useLive.setState({pending: null});
          setNotice("MQTT disconnected. Check command status before retrying.", true);
          break;
        }
        mqtt.send("mct431/operator/command", JSON.stringify(body), 1, false);
        await new Promise(resolve => setTimeout(resolve, 1000));
        const known = useLive.getState().snapshot?.commands.find(c => c.cmd_id === cmd_id);
        if (known) {
          report(known);
          break;
        }
        if (attempt === 2) {
          useLive.setState({pending: null});
          setNotice("MQTT command timed out", true);
        }
        continue;
      }
      const response = await fetch("/api/commands", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body), signal: AbortSignal.timeout(3000),
      });
      const status = await response.json();
      if (status.cmd_id) report(status);
      else if (waiting()) {
        setNotice(status.error.detail || status.error.code, true);
        useLive.setState({pending: null});
      }
      break;
    } catch {
      if (waiting() && !useLive.getState().snapshot?.fault) setNotice(action + " · checking gateway status");
      try {
        const response = await fetch("/api/commands/" + cmd_id, {signal: AbortSignal.timeout(3000)});
        if (response.ok) {
          report(await response.json());
          break;
        }
      } catch { /* Retry the identical command only while the gateway instance matches. */ }
      if (!isLive() || useLive.getState().snapshot?.gateway_id !== body.gateway_id) break;
    }
  }
}

async function post(path: string, body: object) {
  try {
    const gateway_id = useLive.getState().snapshot?.gateway_id;
    const response = await fetch(path, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({gateway_id, ...body}),
    });
    if (!response.ok) {
      const data = await response.json();
      throw new Error(data.error.detail || data.error.code);
    }
    setNotice();
  } catch (error) {
    setNotice((error as Error).message, true);
  }
}

export const station = (action: string, value: number | string | null = null) => post("/api/station", {action, value});
export const experiment = (action: string, args: object = {}) => post("/api/benchmark", {action, ...args});

/** Returns an error message, or null once the gateway has accepted the image. */
export async function uploadFirmware(file: File, password: string): Promise<string | null> {
  try {
    const response = await fetch("/api/firmware", {
      method: "POST", body: await file.arrayBuffer(),
      headers: {"Content-Type": "application/octet-stream", "X-Operator-Password": password},
    });
    if (response.ok) return null;
    const data = await response.json();
    return data.error.detail || data.error.code;
  } catch (error) {
    return (error as Error).message;
  }
}

export function loginMqtt(password: string) {
  if (typeof Paho === "undefined" || !useLive.getState().snapshot?.mqtt) {
    useLive.setState({brokerState: "failed"});
    return;
  }
  const id = "op-" + crypto.getRandomValues(new Uint32Array(2)).join("-");
  const client = new Paho.Client(location.hostname, 9002, "/mqtt", id);
  mqtt = client;
  (window as any).mqttClient = client;  // read by tools/verify_operator.py
  lastMqtt = 0;
  useLive.setState({brokerState: "connecting"});
  client.onConnectionLost = () => useLive.setState({brokerState: "failed"});
  client.onMessageArrived = (message: {payloadString: string}) => {
    const data = JSON.parse(message.payloadString);
    const current = useLive.getState();
    if (data.type === "snapshot" && data.gateway_id === current.snapshot?.gateway_id) {
      lastMqtt = Date.now();
      if (current.transport === "MQTT" && data.event_seq >= current.snapshot!.event_seq) receive(data);
    } else if (data.cmd_id && terminal.has(data.stage)) {
      report(data);
    }
  };
  client.connect({
    userName: "operator", password, timeout: 5,
    onSuccess: () => {
      useLive.setState({brokerState: "connected"});
      client.subscribe("mct431/operator/status");
      client.subscribe("mct431/operator/ack", {qos: 1});
    },
    onFailure: () => useLive.setState({brokerState: "failed"}),
  });
}
