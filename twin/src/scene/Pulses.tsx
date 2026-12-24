// Motion graphics for the messages: every dot is an event the gateway really reported.
import {useFrame} from "@react-three/fiber";
import {useEffect, useMemo, useRef} from "react";
import * as THREE from "three";
import type {GatewayEvent} from "../live/types";
import {COLOURS} from "./kit";

interface Pulse { born: number; device: "A" | "B"; inward: boolean; colour: string }

function direction(e: GatewayEvent): Omit<Pulse, "born"> | null {
  const device = e.device === "A" || e.device === "B" ? e.device : null;
  if (e.kind === "verdict") return {device: "B", inward: true, colour: e.data.verdict === "PASS" ? "#5fd6a4" : "#ff8a7d"};
  if (!device) return null;
  if (e.kind === "request_sent") return {device, inward: false, colour: COLOURS.message};
  if (e.kind === "station_stage" || e.kind === "part_stage") return {device, inward: true, colour: COLOURS.message};
  return null;
}

export function Pulses({events, gatewayId, routes, still}:
  {events: GatewayEvent[]; gatewayId: string; routes: Partial<Record<"A" | "B", THREE.Curve<THREE.Vector3>>>; still: boolean}) {
  const pulses = useRef<Pulse[]>([]);
  const seen = useRef<{id: string; seq: number}>({id: "", seq: 0});
  const dots = useRef<THREE.InstancedMesh>(null!);
  useEffect(() => {
    const newest = events.length ? events[events.length - 1].event_seq : 0;
    if (seen.current.id !== gatewayId) seen.current = {id: gatewayId, seq: newest};
    const now = performance.now();
    let queued = 0;
    for (const e of events) {
      if (e.event_seq <= seen.current.seq) continue;
      const pulse = direction(e);
      if (pulse && !still) pulses.current.push({...pulse, born: now + queued++ * 70});
    }
    seen.current.seq = Math.max(seen.current.seq, newest);
  }, [events, gatewayId, still]);
  const helpers = useMemo(() => ({object: new THREE.Object3D(), colour: new THREE.Color()}), []);
  useFrame(({invalidate}) => {
    const now = performance.now();
    pulses.current = pulses.current.filter(p => now - p.born < 800).slice(-24);
    const {object, colour} = helpers;
    let index = 0;
    for (const pulse of pulses.current) {
      const t = (now - pulse.born) / 800;
      if (t < 0 || !routes[pulse.device]) continue;
      // Each message is a short comet: a bright head and two fading followers.
      for (let tail = 0; tail < 3 && index < dots.current.instanceMatrix.count; tail++) {
        const at = Math.min(1, Math.max(0, t - tail * 0.045));
        routes[pulse.device]!.getPoint(pulse.inward ? 1 - at : at, object.position);
        object.scale.setScalar(1 - tail * 0.28);
        object.updateMatrix();
        dots.current.setMatrixAt(index, object.matrix);
        dots.current.setColorAt(index++, colour.set(pulse.colour));
      }
    }
    dots.current.count = index;
    dots.current.instanceMatrix.needsUpdate = true;
    if (dots.current.instanceColor) dots.current.instanceColor.needsUpdate = true;
    if (pulses.current.length) invalidate();
  });
  return (
    <instancedMesh ref={dots} args={[undefined, undefined, 80]} frustumCulled={false}>
      <sphereGeometry args={[0.14, 12, 10]} />
      <meshBasicMaterial toneMapped={false} />
    </instancedMesh>
  );
}
