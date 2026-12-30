import * as THREE from 'three';
import {OrbitControls} from './OrbitControls.js';

export function cameras(canvas, dims, heads, state) {
  const camera = new THREE.PerspectiveCamera(38, 1, 8, 19000);
  const orbit = new OrbitControls(camera, canvas);
  orbit.enableDamping = true;
  orbit.dampingFactor = .16;
  orbit.maxPolarAngle = Math.PI * .51;
  orbit.minDistance = 86;
  orbit.maxDistance = 7000;
  orbit.screenSpacePanning = true;
  const {w, d, h} = dims;
  const center = new THREE.Vector3(0, h * .505, 0);
  const offset = new THREE.Vector3();
  const focus = new THREE.Vector3();
  const previous = new THREE.Vector3();
  let transition = 0;
  let follow = null;
  let adjusted = false;

  function targetPoint() {
    follow.getWorldPosition(focus);
    if (state.view === 'head') {
      focus.x -= 54;
      focus.y += dims.beam + 12;
      focus.z += 15;
    } else if (state.view === 'drive') {
      focus.y = dims.beam + 8;
      focus.z = dims.beamEnd - 52;
    } else {
      focus.y += 85;
    }
  }
  function select(view, instant = false) {
    state.view = view;
    adjusted = false;
    follow = heads[view] || null;
    const top = view === 'top';
    const slope = Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2);
    if (follow) {
      targetPoint();
      const head = view === 'head', drive = view === 'drive';
      if (view === 'cut' || view === 'grip') document.getElementById('fixture').checked = true;
      if (head) offset.set(-.93, .68, .95);
      else if (drive) offset.set(1, .64, .85);
      else offset.set(-.5, .15, 1);
      const height = head ? Math.max(448, dims.zLength+250) : drive ? 279 : 324;
      offset.normalize().multiplyScalar(Math.max(height, 285 / camera.aspect) / (2 * slope));
    } else if (top) {
      focus.set(0, dims.beam, 0);
      offset.set(0, 1, .001).normalize()
        .multiplyScalar(Math.max(d + 285, (w+235) / camera.aspect) / (2 * slope) + h - dims.beam);
    } else {
      focus.copy(center);
      const direction = new THREE.Vector3(-.29, .52, 1).normalize();
      const right = new THREE.Vector3().crossVectors(camera.up, direction).normalize();
      const up = new THREE.Vector3().crossVectors(direction, right);
      let distance = 0;
      for (const x of [-w/2-30, w/2+30]) for (const y of [0,h]) for (const z of [-d/2-45,d/2+45]) {
        const point = new THREE.Vector3(x, y, z).sub(focus);
        const span = Math.max(Math.abs(point.dot(up)), Math.abs(point.dot(right)) / camera.aspect);
        distance = Math.max(distance, point.dot(direction) + span * 1.085 / slope);
      }
      offset.copy(direction).multiplyScalar(distance);
    }
    previous.copy(focus);
    transition = instant ? 0 : .45;
    if (instant) {
      camera.position.copy(focus).add(offset);
      orbit.target.copy(focus);
      orbit.update();
    }
    document.querySelectorAll('[data-view]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(btn.dataset.view === view));
    });
  }

  orbit.addEventListener('start', () => {
    transition = 0;
    adjusted = true;
  });

  const target = new THREE.Vector3();
  const desired = new THREE.Vector3();
  function update(dt) {
    if (follow) {
      targetPoint();
      target.copy(focus).sub(previous);
      camera.position.add(target);
      orbit.target.add(target);
      previous.copy(focus);
    }
    if (transition > 0) {
      transition = Math.max(0, transition - dt);
      const weight = transition === 0 ? 1 : 1 - Math.exp(-dt / .083);
      camera.position.lerp(desired.copy(focus).add(offset), weight);
      orbit.target.lerp(focus, weight);
    }
    orbit.update();
    // Clip the near rail when following a joint inside the frame.
    const near = follow ? Math.max(8, camera.position.distanceTo(orbit.target) - (state.view === 'head' ? 154 : 132)) : 8;
    if (Math.abs(near - camera.near) > .1) {
      camera.near = near;
      camera.updateProjectionMatrix();
    }
  }
  document.querySelectorAll('[data-view]').forEach(button => {
    button.onclick = () => select(button.dataset.view);
  });
  document.querySelectorAll('[data-zoom]').forEach(button => {
    button.onclick = () => {
      const vector = camera.position.clone().sub(orbit.target);
      const distance = THREE.MathUtils.clamp(vector.length() * Number(button.dataset.zoom),
                                             orbit.minDistance, orbit.maxDistance);
      transition = 0;
      adjusted = true;
      camera.position.copy(orbit.target).add(vector.setLength(distance));
      orbit.update();
    };
  });
  function resize(w, h) {
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    if (!adjusted) select(state.view, true);
  }
  return {camera, resize, update};
}
