import * as THREE from 'three';
import {batchParts, loadParts} from './parts.js';
import {gantry} from './drives.js';
import {tools} from './tools.js';
import {makeWorld} from './world.js';
import {cameras} from './cameras.js';
import {activeStates, state, interpolate} from './state.js';
import {openComponent} from './commissioning.js';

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

export async function createScene(container, read, selectComponent = openComponent) {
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
  const hardware = state.status.mode === 'hardware';
  let previousPhase = '';
  const switches = {};
  const cut = gantry(scene, dims, parts, switches, 'circle');
  const grip = gantry(scene, dims, parts, switches, 'triangle');
  const animateTools = tools(scene, cut.tool, grip.tool, config, dims);
  batchParts(scene);
  const camera = cameras(renderer.domElement, dims, {cut: cut.tool, grip: grip.tool, head:cut.carriage, drive:grip.beam}, state);
  const canvas = renderer.domElement;
  const ray = new THREE.Raycaster();
  let pointer;
  canvas.addEventListener('pointerdown', event => { pointer = event.isPrimary && [event.clientX,event.clientY]; });
  canvas.addEventListener('pointerup', event => {
    if (!event.isPrimary || event.button !== 0 || !pointer ||
        Math.hypot(event.clientX-pointer[0],event.clientY-pointer[1]) > 6) return;
    const rect = canvas.getBoundingClientRect();
    ray.setFromCamera(new THREE.Vector2(2*(event.clientX-rect.left)/rect.width-1,
      1-2*(event.clientY-rect.top)/rect.height), camera.camera);
    for (const hit of ray.intersectObjects(scene.children, true)) {
      let component;
      let visible = true;
      for (let object = hit.object; object; object = object.parent) {
        component ||= object.userData.component;
        visible &&= object.visible;
      }
      if (visible) {
        if (component) selectComponent(component);
        break;
      }
    }
  });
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
    if (!hardware) {
      const phase = state.status.cycle.phase;
      if (phase !== previousPhase && (phase === 'running' || phase === 'paused')) fixture.checked = true;
      previousPhase = phase;
    }
    station.visible = hardware || fixture.checked;
    animateTools(state.status, state.position, state.connected ? dt : 0, station.visible);
    const session = state.status.commissioning;
    const isCommissioning = activeStates.includes(session?.state);
    for (const [key, led] of Object.entries(switches)) {
      const input = key === 'circle_x_max' || key === 'triangle_x_min' ? 'x_reference' : key;
      const triggered = !state.connected ? null : hardware ? state.status.switches[input] :
        isCommissioning ? session.signals[input] : state.status.switches[key];
      led.color.setHex(triggered == null ? 0x8894a0 : triggered ? 0xffc200 : 0xd53113);
      led.emissive.setHex(triggered ? 0xe24508 : 0x280200);
    }
    camera.update(dt);
    renderer.render(scene, camera.camera);
  }
  requestAnimationFrame(animate);
  return Object.keys(parts).length;
}
