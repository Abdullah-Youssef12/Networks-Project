import {useMemo} from "react";
import * as THREE from "three";
import type {GatewayEvent} from "../live/types";
import type {Line} from "../model/line";
import {Block, COLOURS, Screen, X} from "./kit";
import {Pulses} from "./Pulses";
import {Tag} from "./Stations";

const GATEWAY = new THREE.Vector3(-2.4, 0.06, 6);
const route = (to: THREE.Vector3, lift: number) => new THREE.QuadraticBezierCurve3(
  GATEWAY, new THREE.Vector3((GATEWAY.x + to.x) / 2, lift, (GATEWAY.z + to.z) / 2 + 0.6), to);
const ROUTES = {
  A: route(new THREE.Vector3(X.a + 0.5, 0.3, 1.7), 0.06),  // USB cable along the floor
  B: route(new THREE.Vector3(X.b - 0.7, 4.55, -1.3), 5.2), // radio, to the antenna
};

export function Links({line, events, gatewayId, still}: {line: Line; events: GatewayEvent[]; gatewayId: string; still: boolean}) {
  const tubes = useMemo(() => ({
    A: new THREE.TubeGeometry(ROUTES.A, 48, 0.035, 6), B: new THREE.TubeGeometry(ROUTES.B, 64, 0.012, 6),
  }), []);
  return (
    <group>
      <mesh geometry={tubes.A}>
        <meshStandardMaterial color={line.a.up ? "#3d5f8c" : COLOURS.fail} emissive={line.a.up ? "#16345c" : "#511"} />
      </mesh>
      <mesh geometry={tubes.B}>
        <meshBasicMaterial color={COLOURS.message} transparent opacity={line.b.up ? 0.4 : 0.08} depthWrite={false} />
      </mesh>
      <Pulses events={events} gatewayId={gatewayId} routes={ROUTES} still={still} />
      {/* the gateway laptop on its bench */}
      <group position={[GATEWAY.x, 0, GATEWAY.z]}>
        <Block size={[2, 0.12, 1.1]} at={[0, 0.5, 0]} colour={COLOURS.steelDark} />
        {[-0.85, 0.85].map(x => <Block key={x} size={[0.1, 0.5, 0.9]} at={[x, 0.25, 0]} />)}
        <Block size={[1.1, 0.06, 0.7]} at={[0, 0.6, 0.1]} metal colour={COLOURS.steelLight} />
        <Block size={[1.1, 0.7, 0.05]} at={[0, 0.97, -0.27]} colour="#141a22" />
        <Screen at={[0, 0.97, -0.235]} size={[1, 0.6]} title="GATEWAY" value={line.state.toUpperCase()} />
      </group>
      <Tag at={[GATEWAY.x + 2.1, 0.5, GATEWAY.z]}><b>Gateway</b><span>this laptop</span></Tag>
    </group>
  );
}
