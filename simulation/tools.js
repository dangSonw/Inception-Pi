import * as THREE from 'three';
import {box, bolt, cylinder, group, mat, mesh, cable} from './parts.js';

function cutter(tool) {
  // The circular cutting disc turns in the XY plane. Z travel sets the cut depth.
  const drive = group(tool, 0, 51, 0);
  cylinder(drive, 0, 0, -41, 24, 61, mat.nickel, 'z');
  cylinder(drive, 0, 0, -72, 22, 10, mat.black, 'z');
  cylinder(drive, 0, 0, -26, 25, 11, mat.orange, 'z');
  box(drive, 0, 50, -37, 30, 83, 17, mat.plate);
  box(drive, 0, 86, -18, 41, 12, 56, mat.plate);
  bolt(drive, 0, 71, -27, 'z', 5);
  cable(drive, [[0,0,-77],[15,35,-84],[15,78,-62],[14,95,-15]], 3, mat.black);
  const guard = new THREE.Shape();
  guard.absarc(0, 0, 61, -.03, Math.PI+.03, false);
  guard.absarc(0, 0, 53, Math.PI+.03, -.03, true);
  guard.closePath();
  const hood = new THREE.ExtrudeGeometry(guard, {depth: 26, bevelEnabled: false, curveSegments: 32});
  mesh(drive, hood, mat.orange, 0, 0, -13);
  const blade = group(drive);
  cylinder(blade, 0, 0, 0, 51, 3, mat.steel, 'z');
  cylinder(blade, 0, 0, 0, 45, 3.4, mat.nickel, 'z');
  cylinder(blade, 0, 0, 0, 31, 4, mat.steel, 'z');
  for (let i = 0; i < 6; i++) {
    const a = i * Math.PI / 3;
    cylinder(blade, 37*Math.cos(a), 37*Math.sin(a), 0, 4.5, 4, mat.plate, 'z');
    bolt(blade, 19*Math.cos(a), 19*Math.sin(a), 2, 'z');
  }
  cylinder(blade, 0, 0, 0, 12, 15, mat.plate, 'z');
  bolt(blade, 0, 0, 9, 'z', 7);
  box(blade, 37, 0, 2.5, 24, 4, 2, mat.orange);
  const lamp = new THREE.MeshStandardMaterial({color: 0xde3f10});
  cylinder(drive, 0, 57, 14, 5, 4, lamp, 'z');
  return (on, dt) => {
    if (on) blade.rotation.z -= dt * 5 * Math.PI;
    lamp.emissive.setHex(on ? 0xff6714 : 0x180600);
  };
}

function gripper(tool, config) {
  box(tool, 0, 128, 0, 70, 34, 48, mat.black);
  box(tool, 0, 133, 25, 52, 18, 3, mat.teal);
  box(tool, 0, 118, -26, 82, 26, 7, mat.nickel);
  box(tool, 0, 114, 0, 86, 12, 60, mat.teal);
  cable(tool, [[-31,137,-10],[-43,145,-21],[-38,175,-27],[-7,193,-14]], 2, mat.red);
  const plate = new THREE.Shape();
  plate.moveTo(-47, 112);
  plate.lineTo(47, 112);
  plate.lineTo(0, 65);
  plate.closePath();
  mesh(tool, new THREE.ExtrudeGeometry(plate, {depth: 10, bevelEnabled:false}), mat.teal, 0, 0, 22);
  const joints = [];
  for (const sign of [-1, 1]) {
    const jaw = group(tool);
    box(jaw, 0, -18, 0, 10, 72, 35, mat.plate);
    box(jaw, -sign * 7, -30, 0, 5, 45, 34, mat.rubber);
    box(jaw, sign * 3, -24, 0, 8, 49, 36, mat.teal);
    const links = [];
    for (const offset of [0, 16]) {
      const pivot = group(tool, sign * 22, 96 + offset, 0);
      for (const side of [-1, 1]) {
        const z = side * 21;
        box(pivot, 0, -23, z, 10, 46, 6, offset ? mat.nickel : mat.teal);
        cylinder(pivot, 0, -46, z, 7, 8, mat.steel, 'z');
        cylinder(pivot, 0, 0, z, 9, 8, mat.nickel, 'z');
        bolt(pivot, 0, -46, z+side*4, 'z');
        bolt(pivot, 0, 0, z+side*5, 'z');
      }
      links.push(pivot);
    }
    joints.push({jaw, sign, links});
  }
  return degrees => {
    // A parallelogram keeps the gripping pads vertical throughout the stroke.
    const opening = (degrees - config.servo_closed_deg) /
                    (config.servo_open_deg - config.servo_closed_deg);
    const angle = .365 + opening * .69;
    for (const {jaw, sign, links} of joints) {
      for (const link of links) link.rotation.z = sign * angle;
      jaw.position.set(sign * (22 + 46 * Math.sin(angle)), 96 - 46 * Math.cos(angle), 0);
    }
  };
}

function carton(scene) {
  const item = group(scene);
  item.scale.set(1, .50, .70);
  const halves = [];
  for (const sign of [-1, 1]) {
    const half = group(item);
    box(half, 0, 44, sign * 14.5, 58, 88, 28, mat.white);
    box(half, 0, 40, sign * 14.5, 59, 52, 29, mat.blue);
    box(half, 0, 17, sign * 14.5, 59.5, 6, 29.5, mat.aqua);
    box(half, 0, 97, sign * 15, 58, 4, 35, mat.white).rotation.x = sign * .59;
    box(half, 0, 109, sign * 1.8, 58, 9, 3, mat.blue);
    cylinder(half, 0, 46, sign * 30, 11, 2, mat.white, 'z');
    halves.push(half);
  }
  return {item, halves};
}

export function tools(scene, cuttingHead, grippingHead, config, dims) {
  const cuttingTool = group(cuttingHead);
  const grippingTool = group(grippingHead);
  const spin = cutter(cuttingTool);
  const grasp = gripper(grippingTool, config);
  const servoLamp = new THREE.MeshStandardMaterial({color: 0x204c4b});
  const servoIndicator = cylinder(grippingTool, 4, 129, 28, 4, 3, servoLamp, 'z');
  for (const root of [cuttingTool,grippingTool]) {
    box(root, 0, 146, 0, 32, 10, 20, mat.nickel);
    box(root, 0, 163, 20, 30, 30, 4, mat.plate);
  }
  const {item, halves} = carton(scene);
  const tip = new THREE.Vector3();
  let falling = 0;
  let previous = '';
  return (state, positions, dt, enabled) => {
    cuttingTool.visible = grippingTool.visible = item.visible = enabled;
    if (!enabled) return;
    servoIndicator.visible = state.mode === 'hardware';
    if (state.mode === 'hardware') {
      item.visible = false;
      spin(dt > 0 && state.dc_on, 0);
      servoLamp.emissive.setHex(dt > 0 && state.pwm.servo_pwm != null ? 0x32e0a3 : 0x05150f);
      grasp(positions.servo);
      return;
    }
    spin(state.dc_on, dt);
    grasp(positions.servo);
    const part = state.piece;
    if (part.state !== previous) {
      falling = 0;
      previous = part.state;
    }
    const split = part.cut ? 2.5 : 0;
    halves[0].position.z = -split;
    halves[1].position.z = split;
    item.visible = true;
    if (part.state === 'tray') {
      item.position.set(dims.x0 + part.x, dims.table + 1, dims.z0 + part.y);
    } else if (part.state === 'held') {
      grippingHead.getWorldPosition(tip);
      item.position.copy(tip);
    } else {
      // Free fall after opening the jaws, using millimetres and seconds.
      falling += dt;
      item.position.y -= 9810 * dt * (falling - dt / 2);
      item.visible = item.position.y >= 14;
    }
  };
}
