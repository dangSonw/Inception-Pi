import * as THREE from 'three';
import {group, mesh, box, bolt, cylinder, mat, profile} from './parts.js';

export function dimensions(config, layout) {
  const w = config.frame_m.width * 1000;
  const d = config.frame_m.depth * 1000;
  const h = config.frame_m.height * 1000;
  const rail = config.rail_height_mm ?? Math.round(h * .645);
  const beam = rail + 60;
  const tip = beam - 45 - 40 - 150;
  const table = tip - layout.work_z - 5;
  // Centres of the Y bridges lie 60 mm to the right of the TCP.
  const travel = config.travel_mm;
  return {w, d, h, rail, beam, tip, table, travel, minGap:config.collision_gap_mm,
          x0: -travel.x / 2 - 60, z0: -travel.y / 2 - 16,
          track: d/2 - 10, beamEnd: d/2 + 5, zLength: travel.z + 90};
}

function floor(scene, w, d) {
  const ground = new THREE.Mesh(new THREE.PlaneGeometry(20000, 20000),
    new THREE.MeshStandardMaterial({color: 0xe1e6e8, roughness: .93}));
  ground.rotation.x = -Math.PI / 2;
  ground.receiveShadow = true;
  scene.add(ground);
  const grid = new THREE.GridHelper(10000, 100, 0xaab6bf, 0xaab6bf);
  grid.material.transparent = true;
  grid.material.opacity = .24;
  grid.material.depthWrite = false;
  grid.position.y = .4;
  scene.add(grid);

  // Wide contact shadow underneath the whole footprint, plus a smaller one per foot.
  const n = 64;
  const pixels = new Uint8Array(n * n * 4);
  for (let i = 0; i < n * n; i++) {
    const x = (i % n + .5) / n * 2 - 1;
    const y = (Math.floor(i / n) + .5) / n * 2 - 1;
    const alpha = Math.pow(Math.max(0, 1 - x ** 4 - y ** 4), 3);
    pixels.set([255, 255, 255, Math.round(255 * alpha)], 4 * i);
  }
  const mask = new THREE.DataTexture(pixels, n, n);
  mask.magFilter = THREE.LinearFilter;
  mask.needsUpdate = true;
  const shadow = (x, z, width, depth, opacity) => {
    const material = new THREE.MeshBasicMaterial({color: 0x183641, map: mask,
      transparent: true, opacity, depthWrite: false});
    const object = mesh(scene, new THREE.PlaneGeometry(width, depth), material, x, 1, z);
    object.rotation.x = -Math.PI / 2;
    object.castShadow = object.receiveShadow = false;
  };
  shadow(0, 0, w * 1.65, d * 2, .18);
  for (const x of [-w/2, w/2]) for (const z of [-d/2, d/2]) shadow(x, z, 170, 130, .27);
}

function corner(parent, x, y, z, sx, sy, alongDepth = false) {
  const base = group(parent, x, y, z);
  if (alongDepth) base.rotation.y = -Math.PI / 2;
  const plate = new THREE.Shape();
  plate.moveTo(0, 0);
  plate.lineTo(sx * 38, 0);
  plate.lineTo(sx * 38, sy * 8);
  plate.lineTo(sx * 8, sy * 38);
  plate.lineTo(0, sy * 38);
  plate.closePath();
  mesh(base, new THREE.ExtrudeGeometry(plate, {depth: 3, bevelEnabled: false}),
       mat.plate, 0, 0, -8);
  mesh(base, base.children[0].geometry, mat.plate, 0, 0, 5);
  box(base, 1.5*sx, 19*sy, 0, 3, 38, 16, mat.black);
  box(base, 19*sx, 1.5*sy, 0, 38, 3, 16, mat.black);
  bolt(base, 5*sx, 28*sy, 0, 'x');
  bolt(base, 28*sx, 5*sy, 0);
}

function structure(parent, dims) {
  const {w, d, h, rail, track, table} = dims;
  const a = w/2 - 10;
  for (const sign of [-1, 1]) {
    const x = sign*a;
    const z = sign*track;
    for (const side of [-1, 1]) {
      const end = side*track;
      profile(parent, x, h/2, end, 'y', h);
      for (const [level, up] of [[20,1], [rail-40,-1], [h-20,-1]]) {
        corner(parent, x - sign*10, level, end, -sign, up);
        corner(parent, x, level, end-side*10, -side, up, true);
      }
    }
    for (const level of [10, rail-30, h-10]) {
      profile(parent, 0, level, z, 'x', w-40);
      profile(parent, x, level, 0, 'z', d-40);
    }
    profile(parent, 0, rail, z, 'x', w-40, true);
    profile(parent, x, rail, 0, 'z', d-40, true);
  }

  // One roof brace runs front to back. The lower open subframe occupies
  // the left bay, with independent uprights and two sets of cross-ties.
  const brace = -w*.145;
  profile(parent, brace, h-10, 0, 'z', d-40);
  for (const sign of [-1,1]) {
    for (const edge of [-1,1]) {
      box(parent, brace+sign*14, h-21, edge*(track-14), 28, 3, 28, mat.plate);
      bolt(parent, brace+sign*17, h-23, edge*track, 'y');
    }
  }
  const left = -a+34;
  const right = -60 - dims.travel.x*.145;
  const level = table-21;
  const half = track-62;
  for (const x of [left,right]) {
    for (const s of [-1,1]) {
      profile(parent, x, (level+30)/2, s*half, 'y', level-10);
      corner(parent, x+(x === left ? 10 : -10), level-10, s*half, x === left ? 1 : -1, -1);
      corner(parent, x, level-10, s*(half-10), -s, -1, true);
    }
    profile(parent, x, 10, 0, 'z', d-40);
    profile(parent, x, level, 0, 'z', 2*half-20);
  }
  for (const side of [-1,1]) {
    for (const y of [10, level]) {
      profile(parent, (left+right)/2, y, side*half, 'x', right-left-20);
    }
  }
}

function fixture(parent, dims, layout) {
  const {w, d, table, x0, z0, travel} = dims;
  const center = x0 + travel.x/2;
  const row = z0 + travel.y/4;
  const width = travel.x * .43;
  const depth = travel.y * .40;
  box(parent, center, table-5, row, width, 10, depth, mat.nickel);
  box(parent, center, table, row, width-10, 2, depth-10, mat.plate);
  for (const side of [-1,1]) {
    for (const s of [-1,1]) {
      box(parent, center+side*(width/2-23), (table-10)/2, row+s*(depth/2-20),
          16, table-10, 16, mat.plate);
    }
  }
  layout.bins_x.forEach((x, i) => {
    bin(parent, x+x0, layout.bins_y+z0, Math.min(w*.21, travel.x*.235),
        Math.min(d*.33, travel.y*.38), table-66, i);
  });
}

const digits = ['bc', 'abged', 'abgcd'];
const segments = {a:[0,26], b:[14,13], c:[14,-13], d:[0,-26],
                  e:[-14,-13], f:[-14,13], g:[0,0]};

function bin(parent, x, z, w, d, h, index) {
  const body = group(parent, x, 3, z);
  const color = [0x21947d, 0x3277bd, 0xd88a28][index];
  const plastic = new THREE.MeshStandardMaterial({color, roughness: .45});
  const trim = plastic.clone();
  trim.color.multiplyScalar(.61);
  box(body, 0, 6, 0, w-36, 12, d-36, trim);
  for (const side of [-1, 1]) {
    box(body, side*(w/2-11), h/2, 0, 9, h, d-15, plastic).rotation.z = -side * 17/h;
    box(body, 0, h/2, side*(d/2-11), w-5, h, 10, plastic).rotation.x = side * 17/h;
    box(body, side * w/2, h, 0, 17, 22, d+15, trim);
    box(body, 0, h, side * d/2, w, 22, 17, trim);
    for (const shift of [-1, 1]) {
      box(body, shift*(w/2 - 35), h*.49, side*(d/2-5), 8, h*.85, 8, trim).rotation.x = side * 17/h;
    }
  }
  box(body, 0, h-18, d/2 + 6, 100, 20, 22, trim);
  box(body, 0, h-22, d/2 + 18, 78, 12, 7, mat.black);
  const plaque = group(body, 0, h*.55, d/2 - 4);
  plaque.rotation.x = 17/h;
  cylinder(plaque, 0, 0, 0, 51, 5, trim, 'z');
  for (const segment of digits[index]) {
    const [a, b] = segments[segment];
    box(plaque, a, b, 4, a ? 6 : 28, a ? 24 : 6, 2, mat.white);
  }
}

export function makeWorld(scene, cfg, layout) {
  const dims = dimensions(cfg, layout);
  const frame = group(scene);
  frame.name = 'Khung máy';
  floor(scene, dims.w, dims.d);
  structure(frame, dims);
  const station = group(scene);
  station.name = 'Bàn và thùng mô phỏng';
  fixture(station, dims, layout);
  return {dims, station};
}
