import * as THREE from 'three';
import {batchParts, loadParts} from './parts.js';
import {gantry} from './drives.js';
import {tools} from './tools.js';
import {makeWorld} from './world.js';
import {cameras} from './cameras.js';
import {state, interpolate} from './state.js';

function lights(scene) {
  scene.add(new THREE.HemisphereLight(0xf8fcff, 0xc3d2e0, 1.72));
  const key = new THREE.DirectionalLight(0xfff5e2, 2.15);
  key.position.set(1700, 3900, 2300);
  key.castShadow = true;
  key.shadow.mapSize.set(1536, 1536);
  Object.assign(key.shadow.camera, {
    left: -1450, right: 1450, top: 1750, bottom: -1150, near: 500, far: 7600,
  });
  key.shadow.normalBias = 1.2;
  key.shadow.bias = -.00026;
  scene.add(key);
  const rim = new THREE.DirectionalLight(0xd7eeff, 1.8);
  rim.position.set(-1500, 2300, -2300);
  scene.add(rim);
}

export async function createScene(container, read) {
  const parts = await loadParts(read);
  const {config, layout} = state.status;
  const renderer = new THREE.WebGLRenderer({antialias: true, alpha: false, powerPreference: 'high-performance'});
  renderer.setPixelRatio(Math.min(devicePixelRatio, 1.6));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.domElement.setAttribute('aria-label', 'Mô hình ba chiều máy cắt và gắp');
  container.prepend(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xe6edf0);
  scene.fog = new THREE.Fog(0xe6edf0, 3900, 7100);
  lights(scene);
  const {dims, station} = makeWorld(scene, config, layout);
  const fixture = document.getElementById('fixture');
  let previousPhase = '';
  const switches = {};
  const cut = gantry(scene, dims, parts, switches, 'circle');
  const grip = gantry(scene, dims, parts, switches, 'triangle');
  const animateTools = tools(scene, cut.tool, grip.tool, config, dims);
  batchParts(scene);
  const camera = cameras(renderer.domElement, dims, {cut: cut.tool, grip: grip.tool, head:cut.carriage, drive:grip.beam}, state);
  function resize() {
    const {clientWidth: width, clientHeight: height} = container;
    if (!(width && height)) return;
    renderer.setSize(width, height, false);
    camera.resize(width, height);
  }
  cut.move(state.position);
  grip.move(state.position);
  resize();
  new ResizeObserver(resize).observe(container);
  let last = 0;
  function animate(now) {
    requestAnimationFrame(animate);
    if (!state.running || document.hidden || now - last < 1000 / 60 - 1) return;
    const dt = Math.min(.1, (now - last) / 1000);
    last = now;
    interpolate(dt);
    cut.move(state.position);
    grip.move(state.position);
    const phase = state.status.cycle.phase;
    if (phase !== previousPhase && (phase === 'running' || phase === 'paused')) fixture.checked = true;
    previousPhase = phase;
    station.visible = fixture.checked;
    animateTools(state.status, state.position, state.connected ? dt : 0, fixture.checked);
    for (const [key, led] of Object.entries(switches)) {
      const triggered = state.status.switches[key];
      led.color.setHex(triggered ? 0xffc200 : 0xd53113);
      led.emissive.setHex(triggered ? 0xe24508 : 0x280200);
    }
    camera.update(dt);
    renderer.render(scene, camera.camera);
  }
  requestAnimationFrame(animate);
  return Object.keys(parts).length;
}
