import * as THREE from 'three';

const files = {
  switch: 'Ga_CT_nam_ngang.STL',
  motorY: 'Ga_Step_Switch_Dop2.STL',
  idlerY: 'Tro_ga_Step_Switch_Dop2.STL',
  motorZ: 'Ga_Step_Switch_Dop3.STL',
  idlerZ: 'Tro_ga_Step_Switch_Dop3.STL',
  clampZ: 'Ga_Dop3.STL',
};

// Binary STL can begin with "solid". Keep the original CAD datum for the bolt patterns.
export async function loadParts(read = async file => {
  const response = await fetch('./parts/' + file);
  if (!response.ok) throw Error('Thiếu ' + file);
  return response.arrayBuffer();
}) {
  const parts = {};
  await Promise.all(Object.entries(files).map(async ([name, file]) => {
    const data = new DataView(await read(file));
    const faces = data.getUint32(80, true);
    if (data.byteLength !== 84 + faces * 50) throw Error('Lỗi STL ' + file);
    const xyz = new Float32Array(faces * 9);
    for (let i = 0; i < faces; i++) {
      const start = 84 + i * 50 + 12;
      for (let j = 0; j < 9; j++) xyz[i * 9 + j] = data.getFloat32(start + j * 4, true);
    }
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(xyz, 3));
    geometry.computeVertexNormals();
    geometry.name = file;
    geometry.computeBoundingBox();
    parts[name] = geometry;
  }));
  return parts;
}

function finish(color, metalness = .12, roughness = .53) {
  return new THREE.MeshStandardMaterial({color, metalness, roughness});
}

export const mat = {
  anodized: finish(0x171b21, .48, .41),
  edge: finish(0x363e45, .48, .4),
  plate: finish(0x22282e, .36, .42),
  black: finish(0x101a21, .24),
  rubber: finish(0x101317, .05, .82),
  steel: finish(0xc1cfda, .52, .28),
  nickel: finish(0x8298a6, .54, .3),
  white: finish(0xf7faf9),
  orange: finish(0xff4013, .02, .49),
  amber: finish(0xffb123),
  teal: finish(0x009986, .24, .3),
  aqua: finish(0x31e2c2),
  blue: finish(0x3486eb),
  red: finish(0xef4436),
  green: finish(0x00a87a),
  wireBlue: finish(0x2076ce),
};

const cube = new THREE.BoxGeometry(1, 1, 1);
const round = new THREE.CylinderGeometry(1, 1, 1, 20);
const hex = new THREE.CylinderGeometry(1, 1, 1, 6);

export function group(parent, x = 0, y = 0, z = 0) {
  const object = new THREE.Group();
  object.position.set(x, y, z);
  parent.add(object);
  return object;
}

export function mesh(parent, geometry, material, x, y, z) {
  const object = new THREE.Mesh(geometry, material);
  object.position.set(x, y, z);
  object.castShadow = true;
  object.receiveShadow = true;
  parent.add(object);
  return object;
}

export function box(parent, x, y, z, w, h, d, material) {
  const object = mesh(parent, cube, material, x, y, z);
  object.scale.set(w, h, d);
  return object;
}

export function cylinder(parent, x, y, z, radius, height, material, axis = 'y', geometry = round) {
  const object = mesh(parent, geometry, material, x, y, z);
  object.scale.set(radius, height, radius);
  if (axis === 'x') object.rotation.z = -Math.PI / 2;
  if (axis === 'z') object.rotation.x = Math.PI / 2;
  return object;
}

export function bolt(parent, x, y, z, axis = 'y', r = 3.5) {
  cylinder(parent, x, y, z, r, 3.4, mat.steel, axis);
  cylinder(parent, x, y, z, r * .54, 3.6, mat.black, axis, hex);
}

export function cable(parent, points, radius, material) {
  const curve = new THREE.CatmullRomCurve3(points.map(p => new THREE.Vector3(...p)));
  return mesh(parent, new THREE.TubeGeometry(curve, 18, radius, 6), material, 0, 0, 0);
}

// Cross-sections in millimetres. One 2040 profile has two core bores and a
// central hollow web. It is a single extrusion, including at the exposed ends.
function extrusion(double) {
  const shape = new THREE.Shape();
  const half = double ? 20 : 10;
  const slot = [[-4, 0], [-3, 1], [-3, 2], [-6, 2], [-6, 3.5], [-3, 6],
                [3, 6], [6, 3.5], [6, 2], [3, 2], [3, 1], [4, 0]];
  shape.moveTo(-9, -half);
  for (const [cx, cy, ux, uy, length] of [
    [0, -half, 1, 0, 10], [10, 0, 0, 1, half],
    [0, half, -1, 0, 10], [-10, 0, 0, -1, half],
  ]) {
    const point = (x, y) => shape.lineTo(cx + ux*x - uy*y, cy + uy*x + ux*y);
    point(1-length, 0);
    for (const center of length === 10 ? [0] : [-10, 10]) {
      for (const [x, y] of slot) point(center + x, y);
    }
    point(length-1, 0);
  }
  shape.closePath();
  for (const cy of double ? [-10, 10] : [0]) {
    const hole = new THREE.Path();
    hole.absarc(0, cy, 2.15, 0, Math.PI * 2, true);
    shape.holes.push(hole);
  }
  if (double) {
    const web = new THREE.Path();
    web.moveTo(-7.9, -2.4);
    for (const [x,y] of [[-7.9,2.4],[-3,6],[3,6],[7.9,2.4],[7.9,-2.4],[3,-6],[-3,-6]]) {
      web.lineTo(x,y);
    }
    web.closePath();
    shape.holes.push(web);
  }
  const geometry = new THREE.ExtrudeGeometry(shape, {depth: 1, bevelEnabled: false, curveSegments: 7});
  geometry.translate(0, 0, -.5);
  geometry.name = double ? 'V-slot 2040' : 'V-slot 2020';
  return geometry;
}

const single = extrusion(false);
const twin = extrusion(true);
export function profile(parent, x, y, z, axis, length, double = false, bareEnds = false) {
  const geometry = double ? twin : single;
  const element = mesh(parent, geometry, mat.anodized, x, y, z);
  element.scale.z = length;
  if (axis === 'x') element.rotation.y = Math.PI / 2;
  if (axis === 'y') element.rotation.x = -Math.PI / 2;
  if (bareEnds) {
    for (const side of [-1, 1]) {
      const face = mesh(parent, geometry, mat.nickel, x, y, z);
      face.rotation.copy(element.rotation);
      face.translateZ(side * length / 2);
      face.scale.z = .18;
    }
  }
  return element;
}

// Local X runs between the two screws, +Y points towards the screw heads
// and +Z points towards the red plunger. Datum is midway between the holes.
export function limit(parent, switches, name, x, y, z, pitch = 9.5) {
  const sw = group(parent, x, y, z);
  sw.name = name;
  sw.userData.component = name === 'circle_x_max' || name === 'triangle_x_min' ? 'x_reference' : name;
  box(sw, 0, -3.4, -1, 19.8, 6.8, 10, mat.black);
  for (const side of [-1, 1]) {
    bolt(sw, side * pitch/2, 6.5, 0, 'y', 2.4);
    box(sw, side*6, -3.4, -8, 2.8, .9, 5, mat.nickel);
  }
  box(sw, 1, -3.4, 5, 18, 4.4, .8, mat.steel).rotation.y = -.11;
  const contact = finish(0xff3917);
  switches[name] = contact;
  cylinder(sw, 9, -3.4, 7, 2.25, 4.5, contact);
  return sw;
}

// Static siblings share an instanced draw call. Moving joints stay as groups.
export function batchParts(root) {
  const groups = [];
  root.traverse(node => { if (node.isGroup) groups.push(node); });
  for (const parent of groups) {
    const sets = new Map();
    for (const child of parent.children) {
      if (!child.isMesh || child.isInstancedMesh || child.userData.dynamic || child.geometry.name.endsWith('.STL')) continue;
      const key = child.geometry.uuid + child.material.uuid;
      if (!sets.has(key)) sets.set(key, []);
      sets.get(key).push(child);
    }
    for (const items of sets.values()) {
      if (items.length < 2) continue;
      const first = items[0];
      const batch = new THREE.InstancedMesh(first.geometry, first.material, items.length);
      items.forEach((item, i) => {
        item.updateMatrix();
        batch.setMatrixAt(i, item.matrix);
        parent.remove(item);
      });
      batch.castShadow = first.castShadow;
      batch.receiveShadow = first.receiveShadow;
      parent.add(batch);
    }
  }
}
