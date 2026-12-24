import {Html} from "@react-three/drei";
import {useFrame, useThree} from "@react-three/fiber";
import {useRef} from "react";
import * as THREE from "three";
import type {Line} from "../model/line";
import {BELT_Y, Block, COLOURS, FAIL_Z, PASS_Z, Rod, Screen, StackLight, useBurst, X} from "./kit";

export type Selection = {kind: "part"; id: number} | {kind: "a"} | {kind: "b"} | {kind: "bin"; verdict: "PASS" | "FAIL"} | null;
export type Select = (selection: Selection) => void;

export function Tag({at, children, tone, onClick}:
  {at: [number, number, number]; children: React.ReactNode; tone?: string; onClick?: () => void}) {
  // Drei rebuilds a label made before the canvas connects its events, and the rebuilt one stays empty.
  const connected = useThree(state => !!state.events.connected);
  if (!connected) return null;
  return (
    <Html position={at} center zIndexRange={[20, 0]}>
      {/* Stop here, or the same click reaches the canvas and counts as a click on empty space. */}
      <button type="button" className="tag" data-tone={tone}
        onClick={event => { event.stopPropagation(); onClick?.(); }}>{children}</button>
    </Html>
  );
}

const hover = {
  onPointerOver: () => { document.body.style.cursor = "pointer"; },
  onPointerOut: () => { document.body.style.cursor = ""; },
};

export function StationA({line, select, still}: {line: Line; select: Select; still: boolean}) {
  const up = line.a.up;
  const running = line.state === "Running";
  const press = useRef<THREE.Group>(null!);
  // One press stroke for every part the gateway reports.
  useBurst(line.produced, 0.45, still, t => { press.current.position.y = -0.55 * Math.sin(Math.PI * t); });
  const open = () => select({kind: "a"});
  return (
    <group position={[X.a, 0, 0]}>
      <group onClick={event => { event.stopPropagation(); open(); }} {...hover}>
        <Block size={[3.2, 0.3, 3.2]} at={[0, 0.15, 0]} colour={COLOURS.steelDark} />
        <Block size={[2.5, 1.5, 2.6]} at={[-0.25, 1.05, 0]} colour={COLOURS.paint} />
        {/* press frame */}
        {[-1.1, 1.1].map(z => [-1.25, 0.55].map(x =>
          <Rod key={x + ":" + z} radius={0.11} length={1.9} at={[x, 2.7, z]} />))}
        <Block size={[2.4, 0.55, 2.7]} at={[-0.35, 3.85, 0]} colour={COLOURS.paint} />
        <group ref={press}>
          <Rod radius={0.24} length={1.1} at={[-0.35, 3.25, 0]} />
          <Block size={[1.2, 0.28, 1.2]} at={[-0.35, 2.65, 0]} metal colour={COLOURS.steelLight} />
        </group>
        <Block size={[1.4, 0.25, 1.4]} at={[-0.35, 1.9, 0]} metal colour={COLOURS.steelDark} />
        {/* outfeed mouth and hopper */}
        <Block size={[0.16, 1.0, 1.5]} at={[1.05, BELT_Y + 0.5, 0]} colour="#0b0e13" />
        <mesh position={[-1.9, 2.4, 0]} castShadow>
          <cylinderGeometry args={[0.75, 0.25, 1.1, 4, 1]} />
          <meshStandardMaterial color={COLOURS.steelLight} metalness={0.8} roughness={0.35} />
        </mesh>
        <Block size={[1.5, 0.82, 0.14]} at={[-0.25, 1.2, 1.34]} colour="#141a22" />
        <Screen at={[-0.25, 1.2, 1.42]} size={[1.34, 0.68]} title="PARTS MADE" value={up ? String(line.produced) : "- -"} />
        {[0.72, 0.92].map((x, i) => (
          <mesh key={x} position={[x, 1.45 - i * 0.3, 1.33]} rotation={[Math.PI / 2, 0, 0]}>
            <cylinderGeometry args={[0.08, 0.08, 0.08, 16]} />
            <meshStandardMaterial color={i ? COLOURS.fail : COLOURS.pass} />
          </mesh>
        ))}
      </group>
      <StackLight at={[0.55, 4.12, -1]} red={!up || line.state === "Fault"} amber={line.state === "Paused"} green={up && running} />
      <pointLight position={[0.4, 3.1, 1.5]} color={COLOURS.amber} intensity={up && running ? 26 : up ? 8 : 0} distance={9} />
      <Tag at={[-0.6, 5.3, 0]} tone={up ? "ok" : "bad"} onClick={open}>
        <b>Station A</b>
        <span>{up ? <><span id="produced">{line.produced}</span> made</> : "Disconnected"}</span>
      </Tag>
    </group>
  );
}

function Scan({still}: {still: boolean}) {
  const sheet = useRef<THREE.Group>(null!);
  useFrame(({clock, invalidate}) => {
    if (still) return;
    sheet.current.position.x = Math.sin(clock.elapsedTime * 5) * 0.5;
    invalidate();
  });
  return (
    <group ref={sheet}>
      <mesh position={[0, BELT_Y + 0.75, 0]}>
        <boxGeometry args={[0.025, 0.9, 1.15]} />
        <meshBasicMaterial color={COLOURS.scan} transparent opacity={0.35} depthWrite={false} blending={THREE.AdditiveBlending} />
      </mesh>
      <mesh position={[0, BELT_Y + 0.58, 0]}>
        <boxGeometry args={[0.04, 0.015, 1.15]} />
        <meshBasicMaterial color="#ffffff" toneMapped={false} />
      </mesh>
    </group>
  );
}

function Standby({still}: {still: boolean}) {
  const material = useRef<THREE.MeshStandardMaterial>(null!);
  useFrame(({clock, invalidate}) => {
    if (still) return;
    material.current.emissiveIntensity = 0.4 + 1.4 * (0.5 + 0.5 * Math.sin(clock.elapsedTime * 1.8));
    invalidate();
  });
  return (
    <mesh position={[0, 3.55, 1.62]}>
      <sphereGeometry args={[0.13, 16, 12]} />
      <meshStandardMaterial ref={material} color="#3a2c10" emissive={COLOURS.amber} emissiveIntensity={1.2} />
    </mesh>
  );
}

function Beacon({still}: {still: boolean}) {
  const spin = useRef<THREE.Group>(null!);
  const lamp = useRef<THREE.SpotLight>(null!);
  const aim = useRef<THREE.Object3D>(null!);
  useFrame(({invalidate}, delta) => {
    if (lamp.current.target !== aim.current) lamp.current.target = aim.current;
    if (still) return;
    spin.current.rotation.y += delta * 4;
    invalidate();
  });
  return (
    <group position={[0, 4.1, 0]}>
      <mesh>
        <cylinderGeometry args={[0.2, 0.22, 0.34, 20]} />
        <meshStandardMaterial color={COLOURS.fail} emissive={COLOURS.fail} emissiveIntensity={2} transparent opacity={0.9} />
      </mesh>
      <group ref={spin}>
        <spotLight ref={lamp} color={COLOURS.fail} intensity={140} distance={16} angle={0.55} penumbra={0.6} />
        <object3D ref={aim} position={[4, -2.4, 0]} />
      </group>
    </group>
  );
}

const SLEEP = {sensor: "sensor failure", inactivity: "nothing to do", network: "network drop"};

export function StationB({line, select, still}: {line: Line; select: Select; still: boolean}) {
  const {up, asleep, busy, path} = line.b;
  const fault = line.state === "Fault";
  const open = () => select({kind: "b"});
  const lit = up && !asleep;
  const head = useRef<THREE.Group>(null!);
  useFrame(({invalidate}, delta) => {
    const goal = busy && lit ? -0.42 : 0;
    if (Math.abs(head.current.position.y - goal) < 0.005) return;
    head.current.position.y = still ? goal : THREE.MathUtils.damp(head.current.position.y, goal, 9, delta);
    invalidate();
  });
  const last = [...line.parts].reverse().find(part => part.verdict);
  const status = asleep ? "Asleep: " + SLEEP[asleep] : !up ? "Not connected" : busy ? "Inspecting" :
    path === "relay" ? "Ready · second network" : "Ready";
  return (
    <group position={[X.b, 0, 0]}>
      <group onClick={event => { event.stopPropagation(); open(); }} {...hover}>
        {[-1.35, 1.35].map(z => [-0.68, 0.68].map(x => <group key={x + ":" + z}>
          <Block size={[0.22, 3.3, 0.22]} at={[x, 1.65, z]} metal colour={COLOURS.steelLight} />
          <Block size={[0.4, 0.1, 0.4]} at={[x, 0.05, z]} colour={COLOURS.steelDark} />
        </group>))}
        <Block size={[1.8, 0.62, 3.2]} at={[0, 3.55, 0]} colour={COLOURS.paint} />
        {[-1.35, 1.35].map(z => <Block key={z} size={[1.4, 0.12, 0.12]} at={[0, 2.25, z]} colour={COLOURS.steelDark} />)}
        {/* camera head on its slide, with a ring of lamps round the lens */}
        <group ref={head}>
          <Rod radius={0.1} length={0.8} at={[0, 3.0, 0]} />
          <Block size={[0.85, 0.42, 0.85]} at={[0, 2.66, 0]} colour="#1b222c" />
          <Rod radius={0.2} length={0.18} at={[0, 2.38, 0]} colour="#0b0e13" />
          <mesh position={[0, 2.29, 0]} rotation={[Math.PI / 2, 0, 0]}>
            <torusGeometry args={[0.3, 0.045, 12, 32]} />
            <meshStandardMaterial color="#20262e" emissive={COLOURS.scan} emissiveIntensity={lit && busy ? 2.6 : 0.05} toneMapped={false} />
          </mesh>
        </group>
        <Block size={[1.5, 0.66, 0.12]} at={[0, 3.55, 1.64]} colour="#141a22" />
        <Screen at={[0, 3.55, 1.71]} size={[1.34, 0.54]} title={last ? "PART " + last.id : "INSPECTION"}
          value={!lit ? "- -" : last?.verdict ?? "READY"}
          colour={last?.verdict === "FAIL" ? "#ff8a7d" : last?.verdict === "PASS" ? "#5fd6a4" : "#9fd0ff"} />
        {/* antenna: this station is the wireless one */}
        <Rod radius={0.025} length={0.7} at={[-0.7, 4.2, -1.3]} />
        <mesh position={[-0.7, 4.58, -1.3]}>
          <sphereGeometry args={[0.07, 12, 8]} />
          <meshStandardMaterial color={COLOURS.message} emissive={COLOURS.message} emissiveIntensity={lit ? 2 : 0} />
        </mesh>
      </group>
      <StackLight at={[0.65, 3.86, -1.3]} red={fault || (!up && !asleep)} amber={!!asleep || line.state === "Paused"} green={lit && line.state === "Running"} />
      <pointLight position={[0, 2, 0]} color={COLOURS.scan} intensity={lit ? (busy ? 9 : 2) : 0} distance={5} />
      {busy && lit && <Scan still={still} />}
      {asleep && <Standby still={still} />}
      {fault && <Beacon still={still} />}
      <Tag at={[0, 5.55, 0]} tone={fault || (!up && !asleep) ? "bad" : asleep ? "hold" : "ok"} onClick={open}>
        <b>Station B</b>
        <span>{status}</span>
      </Tag>
    </group>
  );
}

/** The arm after the gantry swings toward the bin of the latest verdict. */
export function Diverter({line, still}: {line: Line; still: boolean}) {
  const arm = useRef<THREE.Group>(null!);
  const last = [...line.parts].reverse().find(part => part.verdict);
  const goal = !last ? 0 : last.verdict === "PASS" ? 0.62 : -0.62;
  useFrame(({invalidate}, delta) => {
    if (Math.abs(arm.current.rotation.y - goal) < 0.005) return;
    arm.current.rotation.y = still ? goal : THREE.MathUtils.damp(arm.current.rotation.y, goal, 8, delta);
    invalidate();
  });
  return (
    <group position={[X.gate + 0.35, BELT_Y, 0]}>
      <Rod radius={0.16} length={0.5} at={[0, 0.2, 0]} colour={COLOURS.steelDark} />
      <group ref={arm} position={[0, 0.5, 0]}>
        <Block size={[1.3, 0.12, 0.14]} at={[0.6, 0, 0]} metal colour={COLOURS.amber} />
      </group>
    </group>
  );
}

function Bin({verdict, count, z, select, still}:
  {verdict: "PASS" | "FAIL"; count: number; z: number; select: Select; still: boolean}) {
  const colour = verdict === "PASS" ? COLOURS.pass : COLOURS.fail;
  const flash = useRef<THREE.MeshStandardMaterial>(null!);
  const ring = useRef<THREE.Mesh>(null!);
  useBurst(count, 0.9, still, t => {
    flash.current.emissiveIntensity = 0.45 + (1 - t) * 3.5;
    ring.current.visible = t < 1;
    ring.current.scale.setScalar(0.6 + t * 1.8);
    (ring.current.material as THREE.MeshBasicMaterial).opacity = (1 - t) * 0.8;
  });
  const open = () => select({kind: "bin", verdict});
  return (
    <group position={[X.bin, 0, z]}>
      <group onClick={event => { event.stopPropagation(); open(); }} {...hover}>
        <Block size={[2.6, 0.16, 2.6]} at={[0, 0.08, 0]} colour={COLOURS.steelDark} />
        {[[0, -1.3, 2.7, 0.1], [0, 1.3, 2.7, 0.1], [1.3, 0, 0.1, 2.5], [-1.3, 0, 0.1, 2.5]].map(([x, dz, w, d], i) =>
          <Block key={i} size={[w, 0.62, d]} at={[x, 0.45, dz]} colour={COLOURS.steel} />)}
        {[-1.3, 1.3].map(x => [-1.3, 1.3].map(dz =>
          <Block key={x + ":" + dz} size={[0.18, 0.86, 0.18]} at={[x, 0.43, dz]} metal colour={COLOURS.steelLight} />))}
        <mesh position={[0, 0.79, 1.33]}>
          <boxGeometry args={[2.5, 0.1, 0.12]} />
          <meshStandardMaterial ref={flash} color={colour} emissive={colour} emissiveIntensity={0.45} toneMapped={false} />
        </mesh>
      </group>
      <mesh ref={ring} visible={false} rotation={[-Math.PI / 2, 0, 0]} position={[0, 1.1, 0]}>
        <ringGeometry args={[1.05, 1.15, 48]} />
        <meshBasicMaterial color={colour} transparent depthWrite={false} toneMapped={false} />
      </mesh>
      <Tag at={[1.2, 2.3, 0]} tone={verdict === "PASS" ? "pass" : "fail"} onClick={open}>
        <b>{verdict === "PASS" ? "Pass" : "Fail"}</b>
        <span id={verdict === "PASS" ? "accepted" : "rejected"}>{count}</span>
      </Tag>
    </group>
  );
}

export function Bins({line, select, still}: {line: Line; select: Select; still: boolean}) {
  return (
    <>
      <Bin verdict="PASS" count={line.accepted} z={PASS_Z} select={select} still={still} />
      <Bin verdict="FAIL" count={line.rejected} z={FAIL_Z} select={select} still={still} />
    </>
  );
}
