import {state, ingest} from './state.js';
import {initUI, update, modelStatus, message} from './ui.js';
import {hasLease, initCommissioning, openComponent, owner, releaseLease} from './commissioning.js';

let timer;
let sequence = 0;
let launched = false;
let modelReady = false;
let demoSent = false;
let sending = 0;

async function loadModel() {
  try {
    const {createScene} = await import('./scene.js');
    const count = await createScene(document.getElementById('view'));
    modelReady = true;
    modelStatus(count + ' chi tiết STL', true);
  } catch (error) {
    modelStatus('Lỗi mô hình 3D · ' + error.message, false);
  }
}

async function request(path, options = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 3500);
  try {
    const response = await fetch(path, {...options, cache:'no-store', signal:controller.signal});
    const data = await response.json();
    if (!response.ok) throw Error(data.error || 'HTTP ' + response.status);
    return data;
  } finally {
    clearTimeout(timeout);
  }
}

function schedule(ms) {
  clearTimeout(timer);
  timer = setTimeout(refresh, ms);
}

async function refresh() {
  const ticket = ++sequence;
  try {
    const status = await request('./api/status');
    if (ticket !== sequence) return;
    if (status.mode !== 'simulation') throw Error('Sai chế độ máy chủ');
    const reconnected = !state.connected;
    if (state.status && JSON.stringify(state.status.config.travel_mm) !== JSON.stringify(status.config.travel_mm)) {
      location.reload();
      return;
    }
    ingest(status);
    if (hasLease()) request('./api/action', commandOptions({action:'commission_keepalive', owner})).catch(() => {});
    if (reconnected) message('');
    update();
    if (!launched) {
      launched = true;
      if (status.commissioning?.state === 'inputs') document.querySelector('[data-pane="calib"]').click();
      loadModel().then(() => schedule(0));
    }
    if (modelReady && !demoSent && status.demo_pending && !sending && status.connected &&
        status.workers.vision.state === 'ready') {
      demoSent = true;
      await action({action:'demo'});
      return;
    }
  } catch (error) {
    if (ticket !== sequence) return;
    state.connected = false;
    if (state.status) update();
    else message('Chưa kết nối được Pi · Đang thử lại');
  }
  if (ticket !== sequence) return;
  const active = state.status?.moving || state.status?.cycle.phase === 'running';
  schedule(document.hidden ? 1600 : state.connected ? (active ? 90 : 450) : 1000);
}

async function action(data) {
  if (data.action === 'stop') releaseLease();
  else if (!state.connected || sending) return false;
  sending++;
  state.pending = true;
  sequence++;
  clearTimeout(timer);
  message('');
  try {
    await request('./api/action', commandOptions(data));
    return true;
  } catch (error) {
    message(error.name === 'AbortError' ? 'Pi chưa xác nhận lệnh' : error.message);
    return false;
  } finally {
    sending--;
    state.pending = sending > 0;
    if (!state.pending) schedule(0);
  }
}

function commandOptions(data) {
  return {method:'POST', headers:{'Content-Type':'application/json', 'X-Simulation-Token':window.SIM_TOKEN},
    body:JSON.stringify(data)};
}

initUI(action);
initCommissioning(action);
document.getElementById('cameraShortcut').onclick = () => openComponent('camera');
document.addEventListener('visibilitychange', () => schedule(0));
refresh();
