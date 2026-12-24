import {useFrame} from "@react-three/fiber";
import {useMemo, useRef} from "react";
import * as THREE from "three";
import type {Line} from "../model/line";
import {BELT_Y, Block, canvasTexture, COLOURS, CONCRETE_GRAIN, Rod, X} from "./kit";
import {Tag} from "./Stations";

export function Belt({line, still}: {line: Line; still: boolean}) {
  const texture = useMemo(() => {
    const belt = canvasTexture(64, 64, context => {
      context.fillStyle = "#151a21";
      context.fillRect(0, 0, 64, 64);
      context.fillStyle = "#2a313c";
      context.fillRect(0, 0, 8, 64);
    });
    belt.wrapS = belt.wrapT = THREE.RepeatWrapping;
    belt.repeat.set(26, 1);
    return belt;
  }, []);
  const running = line.state === "Running";
  const queued = line.parts.filter(part => part.place === "queue").length;
  const rollers = useRef<THREE.Group>(null!);
  useFrame(({invalidate}, delta) => {
    if (!running || still) return;
    texture.offset.x -= delta * 1.6;
    for (const roller of rollers.current.children) roller.children[0].rotation.y -= delta * 5;
    invalidate();
  });
  const start = X.a + 1, end = X.gate + 0.4, middle = (start + end) / 2, length = end - start;
  return (
    <group>
      <mesh position={[middle, BELT_Y - 0.02, 0]} rotation={[-Math.PI / 2, 0, 0]} receiveShadow>
        <planeGeometry args={[length, 1.4]} />
        <meshStandardMaterial map={texture} roughness={0.8} />
      </mesh>
      {[-0.8, 0.8].map(z => <group key={z}>
        <Block size={[length, 0.36, 0.14]} at={[middle, BELT_Y - 0.14, z]} colour={COLOURS.paint} />
        <Block size={[length, 0.07, 0.1]} at={[middle, BELT_Y + 0.09, z]} metal colour={COLOURS.steelLight} />
      </group>)}
      <group ref={rollers}>
        {[start + 0.1, end - 0.05].map(x => (
          <group key={x} position={[x, BELT_Y - 0.19, 0]} rotation={[Math.PI / 2, 0, 0]}>
            <mesh>
              <cylinderGeometry args={[0.19, 0.19, 1.62, 8]} />
              <meshStandardMaterial color={COLOURS.steelLight} metalness={0.9} roughness={0.3} flatShading />
            </mesh>
          </group>
        ))}
      </group>
      {/* drive motor */}
      <Block size={[0.5, 0.45, 0.5]} at={[end - 0.1, BELT_Y - 0.3, -1.15]} colour="#1b222c" />
      <Rod radius={0.2} length={0.45} at={[end - 0.1, BELT_Y - 0.3, -1.55]} turn={[Math.PI / 2, 0, 0]} />
      {[-6, -3, 0, 2, 5].map(x => <group key={x}>
        {[-0.72, 0.72].map(z => <group key={z}>
          <Block size={[0.16, BELT_Y - 0.3, 0.16]} at={[x, (BELT_Y - 0.3) / 2, z]} />
          <Rod radius={0.14} length={0.05} at={[x, 0.025, z]} />
        </group>)}
        <Block size={[0.08, 0.08, 1.4]} at={[x, 0.3, 0]} />
      </group>)}
      {X.slots.map((x, i) => (
        <mesh key={i} position={[x, BELT_Y + 0.005, 0]} rotation={[-Math.PI / 2, 0, 0]}>
          <ringGeometry args={[0.66, 0.71, 4, 1, Math.PI / 4]} />
          <meshBasicMaterial color={i < queued ? COLOURS.amber : "#56616f"} toneMapped={false} />
        </mesh>
      ))}
      <Tag at={[(X.slots[1] + X.slots[2]) / 2, 0.15, 2]}>
        <b>Queue</b>
        <span id="depth">{line.depth} / {line.capacity}</span>
      </Tag>
    </group>
  );
}

/** Overhead lamp with a faint cone of light in the dusty air. */
function Lamp({x, on}: {x: number; on: boolean}) {
  return (
    <group position={[x, 7.4, -1]}>
      <Rod radius={0.025} length={1.6} at={[0, 1.1, 0]} colour="#222a34" />
      <mesh castShadow>
        <coneGeometry args={[0.75, 0.55, 24, 1, true]} />
        <meshStandardMaterial color="#29323f" metalness={0.7} roughness={0.4} side={THREE.DoubleSide} />
      </mesh>
      <mesh position={[0, -0.22, 0]} rotation={[Math.PI / 2, 0, 0]}>
        <circleGeometry args={[0.55, 24]} />
        <meshStandardMaterial color="#222" emissive={COLOURS.amber} emissiveIntensity={on ? 2.4 : 0.15} side={THREE.DoubleSide} toneMapped={false} />
      </mesh>
      {on && <mesh position={[0, -3.6, 0]} raycast={() => null}>
        <coneGeometry args={[2.6, 6.8, 32, 1, true]} />
        <meshBasicMaterial color={COLOURS.amber} transparent opacity={0.022} depthWrite={false}
          side={THREE.DoubleSide} blending={THREE.AdditiveBlending} />
      </mesh>}
    </group>
  );
}

export function Hall({line}: {line: Line}) {
  const hazard = useMemo(() => {
    const texture = canvasTexture(64, 64, context => {
      context.fillStyle = "#20262f";
      context.fillRect(0, 0, 64, 64);
      context.fillStyle = "#a8842f";
      context.beginPath();
      context.moveTo(0, 64); context.lineTo(32, 0); context.lineTo(64, 0); context.lineTo(32, 64);
      context.fill();
    });
    texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
    texture.repeat.set(40, 1);
    return texture;
  }, []);
  const working = line.state === "Running" || line.state === "Paused";
  return (
    <group>
      <mesh rotation={[-Math.PI / 2, 0, 0]} position={[0, -0.02, 0]} receiveShadow>
        <planeGeometry args={[90, 60]} />
        <meshStandardMaterial color={COLOURS.floor} map={CONCRETE_GRAIN} roughnessMap={CONCRETE_GRAIN} roughness={0.75} metalness={0.15} />
      </mesh>
      {[-4.6, 4.6].map(z => (
        <mesh key={z} rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.01, z]} receiveShadow>
          <planeGeometry args={[23, 0.3]} />
          <meshStandardMaterial map={hazard} roughness={0.7} />
        </mesh>
      ))}
      {/* back wall with night windows */}
      <Block size={[60, 9, 0.4]} at={[0, 4.5, -12]} colour="#232b36" shadow={false} />
      {[-21, -15, -9, -3, 3, 9, 15, 21].map(x => <group key={x}>
        <mesh position={[x, 5.6, -11.75]}>
          <planeGeometry args={[4, 2.2]} />
          <meshBasicMaterial color="#1c3050" />
        </mesh>
        {[-1, 0, 1].map(i => <Block key={i} size={[0.08, 2.3, 0.05]} at={[x + i, 5.6, -11.7]} colour="#2e3846" shadow={false} />)}
        <Block size={[0.45, 9, 0.5]} at={[x + 3, 4.5, -11.6]} colour="#2a3340" shadow={false} />
      </group>)}
      <Rod radius={0.16} length={50} at={[0, 8.1, -11.2]} turn={[0, 0, Math.PI / 2]} colour="#3b4656" />
      <Rod radius={0.09} length={50} at={[0, 7.6, -11.2]} turn={[0, 0, Math.PI / 2]} colour="#6b5a34" />
      {/* guard rail behind the line */}
      {[-10, -7.5, -5, -2.5, 0, 2.5, 5, 7.5, 10].map(x => <Block key={x} size={[0.1, 1.1, 0.1]} at={[x, 0.55, -5.6]} colour="#8a7130" />)}
      {[0.65, 1.1].map(y => <Rod key={y} radius={0.045} length={20} at={[0, y, -5.6]} turn={[0, 0, Math.PI / 2]} colour="#c99a3a" />)}
      {[[-12, -7], [-13.2, -5.6], [12.6, -6.4]].map(([x, z]) =>
        <Block key={x} size={[1.2, 1.2, 1.2]} at={[x, 0.6, z]} colour="#3a3226" />)}
      {[-6, 0, 6].map(x => <Lamp key={x} x={x} on={working} />)}
    </group>
  );
}
