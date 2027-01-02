import * as THREE from 'three';
import {box, bolt, cable, cylinder, group, mat, mesh} from './parts.js';

const pitch = 2;
const teeth = 20;
const radius = pitch * teeth / (2 * Math.PI);
const tape = new THREE.DataTexture(new Uint8Array([
  14, 17, 20, 255, 15, 18, 22, 255, 41, 45, 49, 255, 29, 32, 36, 255,
]), 4, 1);
tape.wrapS = THREE.RepeatWrapping;
tape.colorSpace = THREE.SRGBColorSpace;
tape.magFilter = THREE.LinearFilter;
tape.minFilter = THREE.LinearMipmapLinearFilter;
tape.generateMipmaps = true;
tape.needsUpdate = true;

// The shaft points along local Y. The origin is the belt pitch centre.
function hub(parent, point, axle, isDrive) {
  const bearing = group(parent, ...point);
  bearing.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), axle);
  const rotor = group(bearing);
  rotor.name = isDrive ? 'Puly chủ động' : 'Puly bị động';
  cylinder(rotor, 0, 0, 0, radius-.35, 8.5, isDrive ? mat.nickel : mat.rubber);
  for (const side of [-1, 1]) {
    cylinder(rotor, 0, side*4.8, 0, 9.1, 1.2, mat.steel);
  }
  if (isDrive) {
    for (let t = 0; t < teeth; ++t) {
      const angle = t * 2*Math.PI / teeth;
      const ridge = box(rotor, radius*Math.sin(angle), 0, radius*Math.cos(angle),
                        .82, 8, .7, mat.steel);
      ridge.rotation.y = angle;
    }
    cylinder(rotor, 0, 6.8, 0, 6.4, 3, mat.nickel);
    cylinder(rotor, 0, 8.4, 0, 2.5, .8, mat.steel);
    box(rotor, 4.5, 8.4, 0, 2.3, .5, 1.5, mat.black);
  } else {
    cylinder(bearing, 0, -2, 0, 2, 18, mat.steel);
    bolt(bearing, 0, 6.8, 0);
    box(rotor, 6, 5.5, 0, 3, .45, 1.3, mat.black);
  }
  return rotor;
}

export function stepper(parent, point, axle, face, label) {
  const body = group(parent, ...point);
  body.name = 'STEP ' + label;
  body.userData.component = label;
  body.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), axle);
  const y = -face;
  box(body, 0, y-19.5, 0, 41.8, 23, 41.8, mat.black);
  for (const end of [y-4, y-35]) {
    box(body, 0, end, 0, 42, 8, 42, mat.nickel);
  }
  cylinder(body, 0, y+1, 0, 11, 2, mat.steel);
  cylinder(body, 0, y/2, 0, 2.5, face, mat.steel);
  for (const x of [-15.5,15.5]) for (const z of [-15.5,15.5]) {
    bolt(body, x, -5, z, 'y', 2.65);
    bolt(body, x, y-39.4, z, 'y', 2.5);
  }
  box(body, 0, y-33, 21.5, 17, 7, 4, mat.white);
  for (const [i, material] of [mat.wireBlue, mat.green, mat.black, mat.red].entries()) {
    const x = i*2.5 - 3.75;
    cable(body, [[x,y-33,22],[x,y-36,31],[x+7,y-43,36],[x+19,y-42,32],
                  [x+25,y-36,23]], .85, material);
  }
}

// Each belt lies in the plane normal to its axle. Two tangent runs meet
// two half wraps, including the small height difference of the Y brackets.
export function belt(parent, drive, idler, axle, label) {
  const motor = hub(parent, drive, axle, true);
  const follower = hub(parent, idler, axle, false);
  const line = new THREE.Vector3(...idler).sub(new THREE.Vector3(...drive));
  const span = line.length();
  const tangent = line.normalize();
  const normal = new THREE.Vector3().crossVectors(axle, tangent);
  const loop = group(parent, ...drive);
  loop.name = 'Đai ' + label;
  loop.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(tangent, normal, axle));
  const textures = [];
  for (const sign of [-1, 1]) {
    const map = tape.clone();
    map.repeat.x = span / pitch;
    map.needsUpdate = true;
    const teethMat = new THREE.MeshStandardMaterial({map, roughness: .8});
    box(loop, span/2, sign*radius, 0, span, 1.45, 6, teethMat);
    textures.push({sign, map});
    const arc = new THREE.Shape();
    const start = sign < 0 ? Math.PI/2 : -Math.PI/2;
    arc.absarc(0, 0, radius+.725, start, start+Math.PI, false);
    arc.absarc(0, 0, radius-.725, start+Math.PI, start, true);
    arc.closePath();
    const wrap = new THREE.ExtrudeGeometry(arc, {depth: 6, bevelEnabled:false, curveSegments:20});
    mesh(loop, wrap, mat.rubber, sign < 0 ? 0 : span, 0, -3);
  }
  return distance => {
    motor.rotation.y = follower.rotation.y = distance/radius;
    for (const {sign, map} of textures) map.offset.x = sign * (distance/pitch % 1);
  };
}

// V-wheels have flanges on either side of the running surface.
export function wheel(parent, x, y, z, horizontal = true) {
  const pivot = group(parent, x, y, z);
  if (!horizontal) pivot.rotation.z = -Math.PI/2;
  const wheel = group(pivot);
  cylinder(wheel, 0, 0, 0, 10, 8, mat.rubber);
  for (const side of [-1, 1]) {
    cylinder(wheel, 0, 4*side, 0, 11.3, 1.9, mat.black);
    cylinder(wheel, 0, 5*side, 0, 7.4, 1.5, mat.nickel);
  }
  cylinder(pivot, 0, 0, 0, 4, 14, mat.steel);
  return wheel;
}

// The clearance holes are cut in the plate so the rails remain visible.
export function carriagePlate(parent, x, y, z, width, depth, holes) {
  const plate = new THREE.Shape();
  const w = width/2, d = depth/2;
  plate.moveTo(-w+4, -d);
  for (const [u, v] of [[w-4,-d],[w,-d+4],[w,d-4],[w-4,d],[-w+4,d],
                         [-w,d-4],[-w,-d+4],[-w+4,-d]]) plate.lineTo(u, v);
  for (const [u,v] of holes) {
    const hole = new THREE.Path();
    hole.absarc(u, v, 2.6, 0, Math.PI*2, true);
    plate.holes.push(hole);
  }
  const solid = new THREE.ExtrudeGeometry(plate, {depth:4, bevelEnabled:false, curveSegments:5});
  solid.translate(0, 0, -2);
  const part = mesh(parent, solid, mat.plate, x, y, z);
  part.rotation.x = Math.PI/2;
  return part;
}
