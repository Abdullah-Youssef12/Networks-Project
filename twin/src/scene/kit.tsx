import {RoundedBox} from "@react-three/drei";
import {useFrame} from "@react-three/fiber";
import {useEffect, useMemo, useRef} from "react";
import * as THREE from "three";

export const COLOURS = {
  hall: "#141a22", floor: "#2a3039", steel: "#56657a", steelDark: "#323b47", steelLight: "#8a98ab",
  paint: "#3f5570", amber: "#ffc861", pass: "#2ba375", fail: "#d84f42", part: "#c3cddb", scan: "#cfe3ff",
  message: "#7fb4ff",
};

export const X = {a: -8.6, slots: [1.1, -0.7, -2.5, -4.3], b: 3.6, gate: 5.9, bin: 8.4};
export const BELT_Y = 1.0;
export const PASS_Z = -2.2, FAIL_Z = 2.2;

export function canvasTexture(width: number, height: number, draw: (context: CanvasRenderingContext2D) => void) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  draw(canvas.getContext("2d")!);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

/** Speckled grey, used to break up flat surfaces the way paint and concrete do. */
function grain(base: number, spread: number, repeat: number) {
  let seed = 7;
  const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const texture = canvasTexture(256, 256, context => {
    const image = context.createImageData(256, 256);
    for (let i = 0; i < image.data.length; i += 4) {
      const value = base + (random() - 0.5) * spread;
      image.data[i] = image.data[i + 1] = image.data[i + 2] = value;
      image.data[i + 3] = 255;
    }
    context.putImageData(image, 0, 0);
    for (let i = 0; i < 60; i++) {
      context.fillStyle = "rgba(0,0,0," + random() * 0.07 + ")";
      context.beginPath();
      context.arc(random() * 256, random() * 256, 4 + random() * 26, 0, Math.PI * 2);
      context.fill();
    }
  });
  texture.wrapS = texture.wrapT = THREE.RepeatWrapping;
  texture.repeat.set(repeat, repeat);
  return texture;
}

export const PAINT_GRAIN = grain(215, 50, 1);
export const CONCRETE_GRAIN = grain(220, 70, 9);

/** A machine panel with softened edges; `metal` picks bare metal instead of paint. */
export function Block({size, at, colour = COLOURS.steel, emissive = "#000000", glow = 0, shadow = true, metal = false}:
  {size: [number, number, number]; at: [number, number, number]; colour?: string; emissive?: string;
   glow?: number; shadow?: boolean; metal?: boolean}) {
  const radius = Math.min(0.06, Math.min(...size) * 0.3);
  return (
    <RoundedBox args={size} radius={radius} smoothness={2} position={at} castShadow={shadow} receiveShadow>
      <meshStandardMaterial color={colour} emissive={emissive} emissiveIntensity={glow}
        metalness={metal ? 0.85 : 0.35} roughness={metal ? 0.3 : 0.5} roughnessMap={PAINT_GRAIN} />
    </RoundedBox>
  );
}

export function Rod({radius, length, at, turn, colour = COLOURS.steelLight}:
  {radius: number; length: number; at: [number, number, number]; turn?: [number, number, number]; colour?: string}) {
  return (
    <mesh position={at} rotation={turn} castShadow>
      <cylinderGeometry args={[radius, radius, length, 20]} />
      <meshStandardMaterial color={colour} metalness={0.9} roughness={0.28} />
    </mesh>
  );
}

/** The red, amber and green tower every production machine carries. */
export function StackLight({at, red, amber, green}:
  {at: [number, number, number]; red: boolean; amber: boolean; green: boolean}) {
  const lamps: [string, boolean][] = [[COLOURS.pass, green], [COLOURS.amber, amber], [COLOURS.fail, red]];
  return (
    <group position={at}>
      <Rod radius={0.04} length={0.5} at={[0, 0.25, 0]} />
      {lamps.map(([colour, on], i) => (
        <mesh key={colour} position={[0, 0.6 + i * 0.2, 0]}>
          <cylinderGeometry args={[0.12, 0.12, 0.18, 20]} />
          <meshStandardMaterial color={on ? colour : "#20262e"} emissive={colour} emissiveIntensity={on ? 2.2 : 0.04}
            toneMapped={false} />
        </mesh>
      ))}
    </group>
  );
}

/** A small machine display, redrawn only when what it says changes. */
export function Screen({at, size, title, value, colour = "#9fd0ff"}:
  {at: [number, number, number]; size: [number, number]; title: string; value: string; colour?: string}) {
  const texture = useMemo(() => canvasTexture(256, Math.round(256 * size[1] / size[0]), context => {
    const {width, height} = context.canvas;
    context.fillStyle = "#07101a";
    context.fillRect(0, 0, width, height);
    context.fillStyle = "rgba(160,200,255,.08)";
    for (let y = 0; y < height; y += 4) context.fillRect(0, y, width, 1);
    context.textAlign = "center";
    context.fillStyle = "#8ba3bd";
    context.font = "600 26px 'IBM Plex Mono', Consolas, monospace";
    context.fillText(title, width / 2, 34);
    context.fillStyle = colour;
    context.font = "700 " + Math.min(68, height - 56) + "px 'IBM Plex Mono', Consolas, monospace";
    context.textBaseline = "middle";
    context.fillText(value, width / 2, (height + 40) / 2);
  }), [title, value, colour, size[0], size[1]]);
  useEffect(() => () => texture.dispose(), [texture]);
  return (
    <mesh position={at}>
      <planeGeometry args={size} />
      <meshBasicMaterial map={texture} toneMapped={false} />
    </mesh>
  );
}

/** Calls `step` with 0..1 for `seconds` after `trigger` changes. */
export function useBurst(trigger: number, seconds: number, still: boolean, step: (progress: number) => void) {
  const last = useRef<number | null>(null);
  const start = useRef<number | null>(null);
  useFrame(({clock, invalidate}) => {
    if (last.current !== trigger) {
      if (last.current !== null && trigger > last.current && !still) start.current = clock.elapsedTime;
      last.current = trigger;
    }
    if (start.current === null) return;
    const progress = Math.min(1, (clock.elapsedTime - start.current) / seconds);
    step(progress);
    if (progress === 1) start.current = null;
    invalidate();
  });
}

/** A part number drawn once onto a small canvas, so no font is fetched from anywhere. */
export function useNumberTexture(value: number) {
  return useMemo(() => canvasTexture(128, 128, context => {
    context.fillStyle = "#0e141c";
    context.beginPath();
    context.roundRect(16, 28, 96, 72, 12);
    context.fill();
    context.fillStyle = "#ffffff";
    context.font = "600 56px 'IBM Plex Mono', Consolas, monospace";
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.fillText(String(value), 64, 67);
  }), [value]);
}
