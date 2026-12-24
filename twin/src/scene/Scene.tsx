import {Environment, Lightformer, OrbitControls} from "@react-three/drei";
import {Canvas, useFrame, useThree} from "@react-three/fiber";
import {useEffect, useRef} from "react";
import * as THREE from "three";
import type {GatewayEvent, Snapshot} from "../live/types";
import type {Line} from "../model/line";
import {Belt, Hall} from "./Hall";
import {COLOURS, X} from "./kit";
import {Parts} from "./Parts";
import {Links} from "./Links";
import {Network} from "./Network";
import {Bins, Diverter, Select, StationA, StationB} from "./Stations";

export type Focus = "line" | "a" | "b" | "network";

const VIEWS: Record<Focus, {target: [number, number, number]; from: [number, number, number]}> = {
  line: {target: [0.3, 1.0, 1.2], from: [1.8, 11, 19.6]},
  a: {target: [X.a + 1, 1.5, 0], from: [X.a + 6, 6, 9]},
  b: {target: [1.4, 1.8, 0], from: [8, 9, 14]},
  network: {target: [2.8, 1.4, 0], from: [3.2, 11.5, 21]},
};

/** Flies to a view when the focus changes, then leaves the camera to the operator. */
function CameraRig({focus, still, shift}: {focus: Focus; still: boolean; shift: number}) {
  const {camera, size, controls, invalidate} = useThree() as any;
  const goal = useRef<{from: THREE.Vector3; target: THREE.Vector3} | null>(null);
  useEffect(() => {
    if (!controls) return;
    // A tall screen looks along the line, so it runs up the screen instead of across it.
    const tall = size.width < size.height;
    const view = tall && focus === "line" ? {target: [0, 0, 0] as [number, number, number], from: [20, 17, 11] as [number, number, number]} :
      tall && focus === "network" ? {target: [0, 1.4, 0] as [number, number, number], from: [1, 14, 22] as [number, number, number]} : VIEWS[focus];
    const target = new THREE.Vector3(...view.target);
    // Narrow screens need more distance to keep the whole line in view.
    const aspect = size.width / size.height;
    const reach = focus === "line" ? (tall ? Math.max(1, 1.05 / aspect) : Math.max(1, 1.75 / aspect)) :
      focus === "network" ? Math.max(1, 1.75 / aspect) : 1;
    const from = new THREE.Vector3(...view.from).sub(target).multiplyScalar(reach).add(target);
    goal.current = {from, target};
    invalidate();
  }, [focus, controls, size.width, size.height]);
  useEffect(() => {
    if (!controls) return;
    const stop = () => { goal.current = null; };
    controls.addEventListener("start", stop);
    return () => controls.removeEventListener("start", stop);
  }, [controls]);
  useEffect(() => {
    camera.setViewOffset(size.width, size.height, 0, shift, size.width, size.height);
    camera.updateProjectionMatrix();
    invalidate();
  }, [size.width, size.height, shift]);
  useFrame((_, delta) => {
    if (!goal.current || !controls) return;
    const ease = still ? 1 : 1 - Math.exp(-delta * 3.5);
    camera.position.lerp(goal.current.from, ease);
    controls.target.lerp(goal.current.target, ease);
    controls.update();
    if (camera.position.distanceTo(goal.current.from) < 0.05) goal.current = null;
    invalidate();
  });
  return null;
}

export default function Scene({line, events, gatewayId, select, focus, still, bright, ghost, network}:
  {ghost: boolean; network: Snapshot | null | false; line: Line; events: GatewayEvent[]; gatewayId: string; select: Select; focus: Focus; still: boolean; bright: boolean}) {
  const hall = bright ? "#3a4453" : COLOURS.hall;
  return (
    <Canvas shadows="percentage" frameloop="demand" dpr={[1, 1.75]} camera={{position: still ? VIEWS.line.from : [-17, 16, 24], fov: 36, near: 0.5, far: 150}}
      onPointerMissed={() => select(null)}
      aria-label="Three dimensional view of the inspection line. The same information is listed in the panels.">
      <color attach="background" args={[hall]} />
      <fog attach="fog" args={[hall, 38, 95]} />
      <ambientLight intensity={bright ? 1.5 : 0.55} />
      <hemisphereLight args={["#b9ccea", "#161a21", bright ? 1.6 : 0.9]} />
      <directionalLight position={[8, 14, 9]} intensity={bright ? 2.4 : 1.4} color="#dbe6ff" castShadow
        shadow-mapSize={[1024, 1024]} shadow-camera-left={-14} shadow-camera-right={14}
        shadow-camera-top={10} shadow-camera-bottom={-10} shadow-bias={-0.0004} />
      {/* reflections are generated here, so no image is downloaded */}
      <Environment resolution={128} frames={1}>
        <Lightformer position={[0, 8, 2]} rotation={[Math.PI / 2, 0, 0]} scale={[14, 4, 1]} intensity={1.6} color="#cfe0ff" />
        <Lightformer position={[-10, 3, 6]} rotation={[0, Math.PI / 3, 0]} scale={[5, 3, 1]} intensity={1.1} color="#ffd9a0" />
        <Lightformer position={[10, 3, 6]} rotation={[0, -Math.PI / 3, 0]} scale={[5, 3, 1]} intensity={0.9} color="#9fbcff" />
      </Environment>
      <Hall line={line} />
      {network !== false ? <Network snapshot={network} events={events} gatewayId={gatewayId} still={still} /> : <>
      <Links line={line} events={events} gatewayId={gatewayId} still={still} />
      <Diverter line={line} still={still} />
      <Belt line={line} still={still} />
      <StationA line={line} select={select} still={still} />
      <StationB line={line} select={select} still={still} />
      <Bins line={line} select={select} still={still} />
      <Parts line={line} onSelect={id => select({kind: "part", id})} still={still} ghost={ghost} />
      </>}
      <OrbitControls makeDefault enablePan={false} minDistance={8} maxDistance={55}
        maxPolarAngle={Math.PI * 0.46} minPolarAngle={0.25} />
      <CameraRig focus={focus} still={still} shift={0} />
    </Canvas>
  );
}
