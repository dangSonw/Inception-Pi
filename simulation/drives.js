import * as THREE from 'three';
import {box, bolt, cable, cylinder, group, limit, mat, mesh, profile} from './parts.js';
import {belt, carriagePlate, stepper, wheel} from './transmission.js';

const up = new THREE.Vector3(0,1,0);
const right = new THREE.Vector3(1,0,0);
const left = new THREE.Vector3(-1,0,0);
const quarter = Math.PI/2;
const holes = [-30,-15,0,15,30].flatMap(x => [-26,-12,12,26].map(y => [x,y]));

function xLimit(parent, parts, switches, name, x, y, z, direction) {
  const mount = group(parent, x, y, z);
  mount.rotation.y = direction*quarter;
  mesh(mount, parts.switch, mat.orange, -15.25, -10, -10);
  for (const side of [-1,1]) bolt(mount, side*16.75, 0, 0, 'x', 3);
  limit(mount, switches, name, 0, 17, 5);
  cable(mount, [[5,14,-4],[6,18,-16],[9,13,-27],[11,5,-40],[12,-12,-61]], 1, mat.amber);
  cable(mount, [[-5,14,-4],[-4,18,-16],[4,13,-27],[8,5,-40],[9,-12,-61]], 1, mat.white);
}

function xDrive(frame, beam, dims, parts, switches, name, side) {
  const {rail, w, track, travel} = dims;
  const z = side * (track - 65);
  const motor = [w/2-44, rail+33, z];
  const idle = [-w/2-24, rail+33, z];
  // The two motors sit on the right cross member. Each belt pulls just
  // one bridge. Both ends of every bridge roll on the same pair of X rails.
  box(frame, w/2-42, rail+18, z, 54, 4, 47, mat.plate);
  box(frame, -w/2-12, rail+22, z, 60, 4, 30, mat.plate);
  for (const offset of [-10,10]) bolt(frame, -w/2+8, rail+25, z+offset);
  stepper(frame, motor, up, 13, name+'_x');
  const spin = belt(frame, motor, idle, up, name+'_x');
  const outer = side === 1 ? 'min' : 'max';
  xLimit(frame, parts, switches, name+'_x_'+outer, -side*(travel.x/2+60),
         rail+10, -side*track, side);
  const wheels = [];
  for (const end of [-1,1]) {
    const lane = end*track;
    carriagePlate(beam, 0, rail+38, lane, 85, 72, holes);
    for (const x of [-25,25]) for (const s of [-1,1]) {
      const roller = wheel(beam, x, rail+10, lane+s*20.6);
      cylinder(beam, x, rail+25, lane+s*20.6, 4.5, 21, mat.nickel);
      bolt(beam, x, rail+41, lane+s*20.6);
      wheels.push({roller, s});
    }
    for (const x of [-16,16]) bolt(beam, x, rail+41, lane);
  }
  // Small offset tabs connect the near run to its plate and leave the return free.
  box(beam, 0, rail+37.5, z+side*19, 34, 4, 27, mat.plate);
  box(beam, 0, rail+32, z+side*6.4, 25, 7, 3.5, mat.black);
  for (const sign of [-1,1]) bolt(beam, sign*10, rail+40, z+side*12);
  return mm => {
    beam.position.x = mm - travel.x/2;
    spin(side*mm);
    for (const {roller, s} of wheels) roller.rotation.y = s*mm/10;
  };
}

function yDrive(beam, carriage, dims, parts, switches, name) {
  const end = dims.beamEnd;
  const y = dims.beam;
  profile(beam, 0, y, 0, 'z', 2*end, true, true);

  // DOP2 motor CAD axes are +Z, -Y, +X in the scene. Hole (39.5,20.5)
  // is the motor centre. The two Ø4 mounting holes sit on the top V-slot.
  const front = group(beam, -10, y+62, end-60);
  front.rotation.set(Math.PI, -quarter, 0, 'YXZ');
  mesh(front, parts.motorY, mat.orange, 0, 0, 0);
  for (const x of [15,50]) bolt(front, x, 52, 27.5, 'z');
  const near = limit(front, switches, name+'_y_max', 3.5, 36, 10, 10);
  near.rotation.set(Math.PI, quarter, 0, 'YXZ');
  const motor = [23, y+41.5, end-20.5];
  stepper(beam, motor, right, 13, name+'_y');

  // The rear support wraps around the exposed 20×40 end face.
  const rear = group(beam, -13, y+57, -end+27);
  rear.rotation.x = Math.PI;
  mesh(rear, parts.idlerY, mat.orange, 0, 0, 0);
  for (const height of [47,67]) bolt(rear, 29.6, height, 17, 'x');
  const far = limit(rear, switches, name+'_y_min', 13, 30, 3, 10);
  far.rotation.x = Math.PI;
  bolt(rear, 21.4, 10, 17, 'x');
  const idle = [23, y+47, -end+10];
  const spin = belt(beam, motor, idle, right, name+'_y');
  cable(beam, [[-5,y+31,-end+25],[-18,y+42,-end+21],[-32,y+41,-end+52],
               [-33,y+22,-end+80],[-24,y+6,-end+108]], 1, mat.amber);
  cable(beam, [[5,y+31,-end+25],[-12,y+47,-end+16],[-30,y+49,-end+46],
               [-35,y+24,-end+81],[-27,y+7,-end+109]], .95, mat.white);

  carriagePlate(carriage, 0, y+29, 0, 72, 90, holes);
  const wheels = [];
  for (const side of [-1,1]) for (const delta of [-25,25]) {
    const x = side*20.6;
    const roller = wheel(carriage, x, y+10, delta);
    wheels.push({roller, side});
    cylinder(carriage, x, y+21.5, delta, 4, 11, mat.nickel);
    bolt(carriage, x, y+32, delta);
  }
  const grip = group(carriage, 23, 0, 0);
  box(grip, 0, -3, 0, 8, 6, 26, mat.black);
  for (const s of [-1,1]) box(grip, 0, 0, s*9, 9, 4, 2, mat.white);
  const slope = (motor[1]-idle[1])/(motor[2]-idle[2]);
  return mm => {
    carriage.position.z = dims.z0 + mm;
    grip.position.y = idle[1] + slope * (carriage.position.z-idle[2]) - 6.37;
    spin(-mm);
    for (const {roller, side} of wheels) roller.rotation.y = -side*mm/10;
  };
}

function zDrive(carriage, dims, parts, switches, name) {
  const support = group(carriage, -50, dims.beam, 0);
  const slide = group(support);
  slide.name = 'Cột Z ' + name;
  const length = dims.zLength;
  const column = profile(slide, -10, length/2, 0, 'y', length, true);
  column.rotateZ(quarter);

  // DOP3: the lower motor and the upper return pulley travel WITH the
  // extrusion. The red belt clamp is fixed to the Y carriage's wheel axle.
  const lower = group(slide, 10, -40, -15);
  lower.rotation.y = -quarter;
  mesh(lower, parts.motorZ, mat.orange, 0, 0, 0);
  for (const x of [-1.5,31.5]) bolt(lower, x, 50, 10, 'x');
  const min = limit(lower, switches, name+'_z_min', 15.25, 32, 47);
  min.rotation.set(quarter,0,Math.PI,'ZXY');
  const drive = [-23,-14,54.5];
  stepper(slide, drive, left, 13, name+'_z');

  const upper = group(slide, -41, length-20, -15);
  mesh(upper, parts.idlerZ, mat.black, 0, 0, 0);
  bolt(upper, 41, 10, 31.5, 'z');
  bolt(upper, 32.5, 12.5, 69, 'x');
  const max = limit(upper, switches, name+'_z_max', 5, 18, 14.75);
  max.rotation.set(0, -quarter, quarter, 'ZYX');
  const follower = [-23,length-7.5,54];
  const spin = belt(slide, drive, follower, left, name+'_z');
  for (const [i,wire] of [mat.white,mat.amber].entries()) {
    const offset = i*3;
    cable(slide, [[-38,-4,offset],[-49,-12,offset],[-55,-33,offset],[-63,-47,offset]], 1, wire);
    cable(slide, [[-38,length,offset],[-51,length+14,offset],[-71,length+9,offset],
                  [-81,length-7,offset],[-90,length-40,offset]], 1, wire);
  }

  const plate = carriagePlate(support, -33.5, 0, 0, 82, 80, holes);
  plate.rotation.set(quarter, 0, quarter, 'ZXY');
  box(support, 19, 29, 0, 12, 4, 78, mat.plate);
  box(support, 13, 0, 0, 4, 81, 80, mat.plate);
  const wheels = [];
  for (const z of [-20.6,20.6]) for (const height of [-25,25]) {
    const roller = wheel(support, -20, height, z, false);
    wheels.push({roller, z});
    cylinder(support, -11, height, z, 3, 46, mat.nickel, 'x');
    bolt(support, 16, height, z, 'x');
  }
  const clamp = group(support, -14.5, -35, 10.6);
  clamp.rotation.y = -quarter;
  mesh(clamp, parts.clampZ, mat.orange, 0, 0, 0);
  bolt(clamp, 10, 10, 27.5, 'z', 4);
  for (const y of [5.5,14.5]) box(clamp, 35.5, y, 8.5, 7, 2.2, 6, mat.white);
  const tool = group(slide, -10, -190, 0);
  tool.name = 'TCP ' + name;
  return {
    tool, slide,
    move(mm) {
      slide.position.y = -45 - mm;
      spin(-mm);
      for (const {roller,z} of wheels) roller.rotation.x = Math.sign(z)*mm/10;
    },
  };
}

export function gantry(scene, dims, parts, switches, name) {
  const frame = group(scene);
  const beam = group(scene);
  const carriage = group(beam);
  const cutter = name === 'circle';
  frame.name = 'Truyền động X ' + name;
  beam.name = 'Dầm Y ' + name;
  carriage.name = 'Xe Y ' + name;
  const x = xDrive(frame, beam, dims, parts, switches, name, cutter ? 1 : -1);
  const y = yDrive(beam, carriage, dims, parts, switches, name);
  const z = zDrive(carriage, dims, parts, switches, name);
  const flag = cutter ? 1 : -1;
  const reach = Math.min(66, dims.minGap/2-6);
  const flagZ = -dims.track+75;
  box(beam, flag*(reach+8)/2, dims.beam, flagZ, reach-8, 6, 22, mat.plate);
  if (cutter) {
    limit(beam, switches, 'collision', reach, dims.beam+7, flagZ).rotation.y = quarter;
  } else {
    box(beam, -reach, dims.beam+5, flagZ, 3, 16, 20, mat.nickel);
  }
  return {
    beam, carriage, slide:z.slide, tool:z.tool,
    move(positions) {
      x(positions[name+'_x']);
      y(positions[name+'_y']);
      z.move(positions[name+'_z']);
    },
  };
}
