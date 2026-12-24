import {RoundedBox} from "@react-three/drei";
import {useFrame} from "@react-three/fiber";
import {useEffect, useRef} from "react";
import * as THREE from "three";
import type {Line, TwinPart} from "../model/line";
import {BELT_Y, COLOURS, FAIL_Z, PAINT_GRAIN, PASS_Z, X, useNumberTexture} from "./kit";

const BIN_ROOM = 12;

/** Where a part belongs; newer results sit on top of older ones in a bin. */
function target(part: TwinPart, order: number): [number, number, number] {
  if (part.place === "queue") return [X.slots[part.slot] ?? X.slots[3], BELT_Y + 0.33, 0];
  if (part.place === "inspect") return [X.b, BELT_Y + 0.33, 0];
  const z = part.place === "pass" ? PASS_Z : FAIL_Z;
  return [X.bin - 0.55 + (order % 2) * 1.1, 0.45 + Math.floor(order / 4) * 0.56, z - 0.55 + (Math.floor(order / 2) % 2) * 1.1];
}

function Part({part, order, fresh, onSelect, still, ghost}:
  {part: TwinPart; order: number; fresh: boolean; onSelect: (id: number) => void; still: boolean; ghost: boolean}) {
  const mesh = useRef<THREE.Group>(null!);
  const label = useNumberTexture(part.id);
  const goal = useRef(new THREE.Vector3(...target(part, order)));
  goal.current.set(...target(part, order));
  const colour = part.place === "pass" ? COLOURS.pass : part.place === "fail" ? COLOURS.fail :
    part.place === "inspect" ? "#7fa7e8" : COLOURS.part;

  useEffect(() => {
    // New parts leave station A; parts already there when the page opens stay put.
    mesh.current.position.copy(goal.current);
    if (fresh && !still) mesh.current.position.set(X.a + 1.6, BELT_Y + 0.33, 0);
  }, []);

  useFrame(({invalidate}, delta) => {
    const position = mesh.current.position;
    const distance = position.distanceTo(goal.current);
    if (distance < 0.01) return;
    if (still) position.copy(goal.current);
    else {
      position.lerp(goal.current, 1 - Math.exp(-delta * 7));
      // Lift over the bin wall on the way in.
      if (part.place === "pass" || part.place === "fail") {
        position.y += Math.min(2.2, Math.abs(position.x - goal.current.x)) * delta * 2.5;
      }
    }
    invalidate();
  });

  return (
    <group ref={mesh} onClick={event => { event.stopPropagation(); onSelect(part.id); }}
      onPointerOver={() => { document.body.style.cursor = "pointer"; }}
      onPointerOut={() => { document.body.style.cursor = ""; }}>
      {/* a machined housing: body, lid, verdict band and four screws */}
      <RoundedBox args={[0.92, 0.42, 0.92]} radius={0.08} position={[0, -0.05, 0]} castShadow receiveShadow>
        <meshStandardMaterial transparent={ghost} opacity={ghost ? 0.5 : 1} color={COLOURS.part} metalness={0.8} roughness={0.34} roughnessMap={PAINT_GRAIN} />
      </RoundedBox>
      <RoundedBox args={[0.95, 0.12, 0.95]} radius={0.04} position={[0, -0.04, 0]}>
        <meshStandardMaterial transparent={ghost} opacity={ghost ? 0.5 : 1} color={colour} emissive={colour} emissiveIntensity={0.45} />
      </RoundedBox>
      <RoundedBox args={[0.74, 0.14, 0.74]} radius={0.05} position={[0, 0.2, 0]} castShadow>
        <meshStandardMaterial transparent={ghost} opacity={ghost ? 0.5 : 1} color={colour} metalness={0.45} roughness={0.4} />
      </RoundedBox>
      {[-0.27, 0.27].map(x => [-0.27, 0.27].map(z => (
        <mesh key={x + ":" + z} position={[x, 0.28, z]}>
          <cylinderGeometry args={[0.045, 0.045, 0.03, 10]} />
          <meshStandardMaterial transparent={ghost} opacity={ghost ? 0.5 : 1} color="#e8edf4" metalness={1} roughness={0.25} />
        </mesh>
      )))}
      <mesh position={[0, 0.3, 0]} rotation={[-Math.PI / 2, 0, 0]} raycast={() => null}>
        <planeGeometry args={[0.62, 0.62]} />
        <meshBasicMaterial map={label} transparent toneMapped={false} />
      </mesh>
    </group>
  );
}

export function Parts({line, onSelect, still, ghost}: {line: Line; onSelect: (id: number) => void; still: boolean; ghost: boolean}) {
  const seen = useRef({batch: "", ids: new Set<number>(), first: true});
  if (seen.current.batch !== (line.batchId ?? "")) {
    seen.current = {batch: line.batchId ?? "", ids: new Set(), first: seen.current.batch === "" && seen.current.first};
  }
  const bins = {pass: line.parts.filter(p => p.place === "pass"), fail: line.parts.filter(p => p.place === "fail")};
  return (
    <>
      {line.parts.map(part => {
        let order = 0;
        if (part.place === "pass" || part.place === "fail") {
          const bin = bins[part.place];
          order = bin.indexOf(part) - Math.max(0, bin.length - BIN_ROOM);
          if (order < 0) return null;
        }
        const fresh = !seen.current.ids.has(part.id) && !seen.current.first;
        seen.current.ids.add(part.id);
        return <Part key={line.batchId + ":" + part.id + ghost} ghost={ghost} part={part} order={order} fresh={fresh}
          onSelect={onSelect} still={still} />;
      })}
      <Settle seen={seen} />
    </>
  );
}

function Settle({seen}: {seen: React.MutableRefObject<{first: boolean}>}) {
  useEffect(() => { seen.current.first = false; });
  return null;
}
