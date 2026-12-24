// The two isolated networks and the tunnel that is the only way between them.
import {useFrame} from "@react-three/fiber";
import {useMemo, useRef} from "react";
import * as THREE from "three";
import type {GatewayEvent, Snapshot} from "../live/types";
import {Block, COLOURS, Rod, Screen} from "./kit";
import {Pulses} from "./Pulses";
import {Tag} from "./Stations";

const v = (x: number, y: number, z: number) => new THREE.Vector3(x, y, z);
const LAPTOP = v(-6.6, 0.9, 1.9), BOARD_A = v(-9.4, 0.55, 0.6), BOARD_HOME = v(-3.6, 0.55, 0.5),
  BROKER = v(-5.4, 1.3, -2.3), CLOUD = v(0, 5, -0.5), PHONE = v(5, 1.1, 0.6), BOARD_AWAY = v(8, 0.55, -0.8);
const arc = (from: THREE.Vector3, to: THREE.Vector3, lift: number) =>
  new THREE.QuadraticBezierCurve3(from, from.clone().add(to).multiplyScalar(0.5).setY(Math.max(from.y, to.y) + lift), to);

function path(...curves: THREE.Curve<THREE.Vector3>[]) {
  const joined = new THREE.CurvePath<THREE.Vector3>();
  curves.forEach(curve => joined.add(curve));
  return joined;
}

const ROUTES = {
  usb: arc(LAPTOP, BOARD_A, 0.2), lan: arc(LAPTOP, BOARD_HOME, 1.4),
  tunnel: path(arc(LAPTOP, BROKER, 0.3), arc(BROKER, CLOUD, 0.8), arc(CLOUD, PHONE, 0.8), arc(PHONE, BOARD_AWAY, 0.8)),
};

function Wire({curve, on, colour = COLOURS.message, radius = 0.035}:
  {curve: THREE.Curve<THREE.Vector3>; on: boolean; colour?: string; radius?: number}) {
  const geometry = useMemo(() => new THREE.TubeGeometry(curve, 120, radius, 6), [curve, radius]);
  return (
    <mesh geometry={geometry}>
      <meshBasicMaterial color={colour} transparent opacity={on ? 0.75 : 0.14} depthWrite={false} />
    </mesh>
  );
}

function Board({name, note, tone}: {name: string; note: string; tone?: string}) {
  return (
    <>
      <Block size={[1.5, 0.12, 0.85]} at={[0, 0, 0]} colour="#14452f" />
      <Block size={[0.55, 0.14, 0.62]} at={[0.3, 0.13, 0]} metal colour={COLOURS.steelLight} />
      {[-0.36, 0.36].map(z => <Block key={z} size={[1.3, 0.1, 0.07]} at={[-0.05, 0.1, z]} colour="#0b0e13" />)}
      <Block size={[0.22, 0.14, 0.3]} at={[-0.68, 0.1, 0]} metal />
      <Tag at={[0, 1, 0]} tone={tone}><b>{name}</b><span>{note}</span></Tag>
    </>
  );
}

export function Network({snapshot, events, gatewayId, still}:
  {snapshot: Snapshot | null; events: GatewayEvent[]; gatewayId: string; still: boolean}) {
  const connected = !!snapshot?.devices.B.connected;
  const route = connected ? snapshot!.station.path : null;
  const info = snapshot?.station.info ?? {};
  const away = (snapshot?.station.path ?? snapshot?.station.desired_path) === "relay";
  const board = useRef<THREE.Group>(null!);
  const goal = away ? BOARD_AWAY : BOARD_HOME;
  useFrame(({invalidate}, delta) => {
    if (board.current.position.distanceTo(goal) < 0.01) return;
    if (still) board.current.position.copy(goal);
    else {
      board.current.position.x = THREE.MathUtils.damp(board.current.position.x, goal.x, 3, delta);
      board.current.position.z = THREE.MathUtils.damp(board.current.position.z, goal.z, 3, delta);
      // It hops between the platforms.
      board.current.position.y = goal.y + Math.min(2.5, Math.abs(board.current.position.x - goal.x) * 0.6);
    }
    invalidate();
  });
  const pulseRoutes = useMemo(() => ({A: ROUTES.usb, B: away ? ROUTES.tunnel : ROUTES.lan}), [away]);
  const note = !connected ? (snapshot?.station.sleeping ? "asleep" : "offline") : info.ip ?? "";
  return (
    <group>
      {([[-6.5, "#22324a", "Main network", "laptop, board A"], [6.5, "#3a2f45", "Second network", "separate from the main one"]] as const).map(
        ([x, colour, name, what]) => (
          <group key={name} position={[x, 0, 0]}>
            <Block size={[7.6, 0.3, 6]} at={[0, 0.15, 0]} colour={colour} />
            <Tag at={[0, 0.4, 3.6]}><b>{name}</b><span>{what}</span></Tag>
          </group>
        ))}
      <group position={[LAPTOP.x, 0.33, LAPTOP.z]}>
        <Block size={[1.4, 0.08, 0.9]} at={[0, 0, 0]} metal colour={COLOURS.steelLight} />
        <Block size={[1.4, 0.9, 0.06]} at={[0, 0.48, -0.42]} colour="#141a22" />
        <Screen at={[0, 0.48, -0.385]} size={[1.28, 0.78]} title="GATEWAY" value={snapshot?.state.toUpperCase() ?? "- -"} />
        <Tag at={[0, 0.3, 1]}><b>Laptop</b><span>gateway</span></Tag>
      </group>
      <group position={[BROKER.x, 0.3, BROKER.z]}>
        <Block size={[0.8, 1.3, 0.8]} at={[0, 0.65, 0]} colour={COLOURS.paint} />
        {[0.35, 0.65, 0.95].map(y => <Block key={y} size={[0.6, 0.06, 0.04]} at={[0, y, 0.41]} colour="#0b0e13" emissive={COLOURS.message} glow={route === "relay" ? 1.5 : 0.2} />)}
        <Tag at={[0, 1.9, 0]}><b>Broker</b><span>Mosquitto</span></Tag>
      </group>
      <group position={[BOARD_A.x, BOARD_A.y, BOARD_A.z]}>
        <Board name="Board A" note="USB cable" tone={snapshot?.devices.A.connected ? "ok" : "bad"} />
      </group>
      <group ref={board} position={BOARD_HOME.toArray()}>
        <Board name="Board B" note={note} tone={connected ? "ok" : "hold"} />
      </group>
      <group position={[PHONE.x, 0.3, PHONE.z]}>
        <Block size={[0.8, 1.5, 0.12]} at={[0, 0.8, 0]} colour="#0b0e13" />
        <Screen at={[0, 0.8, 0.065]} size={[0.68, 1.3]} title="HOTSPOT" value={away && connected ? "B" : "- -"} />
        <Tag at={[0, 2, 0]}><b>Phone</b><span>mobile data</span></Tag>
      </group>
      <group position={[CLOUD.x, CLOUD.y, CLOUD.z]}>
        {([[0, 0, 0, 0.7], [-0.7, -0.15, 0, 0.5], [0.7, -0.15, 0, 0.55], [0.2, 0.35, -0.1, 0.45]] as const).map(([x, y, z, r], i) => (
          <mesh key={i} position={[x, y, z]}>
            <sphereGeometry args={[r, 20, 16]} />
            <meshStandardMaterial color="#8a9ab3" emissive="#2b4268" emissiveIntensity={route === "relay" ? 0.9 : 0.2} />
          </mesh>
        ))}
        <Tag at={[0, 1.3, 0]} tone={route === "relay" ? "ok" : undefined}><b>Cloudflare tunnel</b><span>internet</span></Tag>
      </group>
      <Rod radius={0.02} length={0.9} at={[-8, 0.75, -2]} />
      <Block size={[1, 0.25, 0.6]} at={[-8, 0.43, -2]} colour="#0b0e13" />
      <Tag at={[-8.6, 1.7, -2]}><b>Access point</b><span>main network</span></Tag>
      <Wire curve={ROUTES.usb} on={!!snapshot?.devices.A.connected} colour="#5d7fae" />
      <Wire curve={ROUTES.lan} on={route === "direct"} />
      <Wire curve={ROUTES.tunnel} on={route === "relay"} colour="#b79cff" radius={0.06} />
      <Pulses events={events} gatewayId={gatewayId + ":network"} routes={pulseRoutes} still={still} />
    </group>
  );
}
