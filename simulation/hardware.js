import {axes, labels, ingest, state} from './state.js';

const byId = id => document.getElementById(id);
const axisLabels = Object.fromEntries(axes.map((axis, i) => [axis, labels[i]]));
const inputs = {estop:'Dừng khẩn', collision:'Va chạm', x_reference:'Mốc X'};
for (const axis of axes) {
  for (const end of ['min','max']) inputs[axis + '_' + end] = axisLabels[axis] + ' ' + end.toUpperCase();
}
delete inputs.circle_x_max;
delete inputs.triangle_x_min;
const stepFields = {
  step:'Chân STEP', dir:'Chân DIR', steps_per_mm:'Xung/mm',
  driver_pulses_rev:'Xung/vòng của driver', driver_current_a:'Dòng driver (A)',
  test_steps:'Số xung mỗi lượt', test_speed:'Tốc độ tối đa (xung/s)',
  test_accel:'Gia tốc tối đa (xung/s²)', test_jerk:'Jerk tối đa (xung/s³)', test_pulse_us:'Độ rộng STEP (µs)',
};
const toolFields = {cutter_pwm:'Chân PWM dao', servo_pwm:'Chân PWM servo', servo_us:'Xung servo (µs)'};
const owner = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2,'0')).join('');
let selected = axes[0];
let pending = false;
let owned = false;
let stopGeneration = 0;
let lastError = '';
let settingsKey = '';
let previewId = null;
let startedScene = false;

function selectAxis(axis) {
  selected = axis;
  byId('settingsTarget').value = axis;
  render();
}

const rows = axes.map(axis => {
  const row = byId('axes').insertRow();
  const button = document.createElement('button');
  button.textContent = axisLabels[axis];
  button.onclick = () => selectAxis(axis);
  row.insertCell().append(button);
  for (let i = 0; i < 3; i++) row.insertCell();
  return row;
});
for (const [target,label] of Object.entries({...axisLabels, tools:'PWM', enable:'ENABLE', ...inputs})) {
  byId('settingsTarget').add(new Option(label, target));
}
byId('settingsTarget').onchange = () => {
  const value = byId('settingsTarget').value;
  if (axes.includes(value)) selected = value;
  render();
};

async function api(data, keepalive = false) {
  const response = await fetch('./api/action', {
    method:'POST', keepalive, signal:keepalive ? undefined : AbortSignal.timeout(3500),
    headers:{'Content-Type':'application/json','X-Simulation-Token':window.SIM_TOKEN},
    body:JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) throw Error(result.error);
}

async function action(data) {
  if (pending && data.action !== 'stop') return;
  const stopping = data.action === 'stop';
  if (stopping) {
    stopGeneration++;
    owned = false;
  }
  const generation = stopGeneration;
  pending = true;
  lastError = '';
  render();
  try {
    await api(data);
    if (data.action === 'output' && generation === stopGeneration) owned = true;
  } catch (error) {
    lastError = error.message;
  } finally {
    pending = false;
    render();
  }
}

byId('stop').onclick = () => action({action:'stop'});
window.addEventListener('keydown', e => { if (e.key === 'Escape') byId('stop').click(); });
function release() {
  if (!owned) return;
  owned = false;
  api({action:'stop'}, true).catch(() => {});
}
document.addEventListener('visibilitychange', () => { if (document.hidden) release(); });
window.addEventListener('pagehide', release);
for (const [button,direction] of [['minus',-1],['plus',1]]) {
  byId(button).onclick = () => action({action:'output', owner, target:selected, direction});
}
for (const [button,target] of [['cut','cutter_pwm'],['servo','servo_pwm']]) {
  byId(button).onclick = () => action({action:'output', owner, target});
}
byId('reference').onsubmit = event => {
  event.preventDefault();
  action({action:'reference', axis:selected, position:Number(new FormData(event.target).get('position'))});
};
byId('settings').onsubmit = event => {
  event.preventDefault();
  const changes = Object.fromEntries([...new FormData(event.target)].map(([key,value]) =>
    [key, value === '' ? null : Number(value)]));
  action({action:'configure_io', changes});
};
byId('camera').elements.fill.onchange = event => { byId('holeLimit').hidden = !event.target.checked; };
byId('camera').onsubmit = event => {
  event.preventDefault();
  const form = event.target.elements;
  action({action:'scan', source:'text', text_camera:'usb',
    prompts:form.prompts.value.split(/[,\n]/).map(p => p.trim()).filter(Boolean),
    conf:form.conf.valueAsNumber, fill_holes:form.fill.checked, max_hole_area:form.area.valueAsNumber});
};

function drawSettings(s, disabled) {
  const target = byId('settingsTarget').value;
  const axis = s.wiring.axes[target];
  const fields = axis ? stepFields : target === 'tools' ? toolFields : {[target]:'Chân tín hiệu'};
  const values = Object.entries(fields).map(([key,label]) => [axis ? target + '.' + key : key,
    label, axis ? axis[key] : s.wiring.inputs[key] ?? s.wiring[key]]);
  const key = JSON.stringify([target,values]);
  const form = byId('settings');
  if (key !== settingsKey) {
    settingsKey = key;
    form.replaceChildren();
    for (const [name,label,value] of values) {
      const row = document.createElement('label');
      const input = document.createElement('input');
      input.type = 'number';
      input.step = 'any';
      input.name = name;
      input.value = value ?? '';
      row.append(label, input);
      form.append(row);
    }
    const save = document.createElement('button');
    save.textContent = 'Lưu';
    form.append(save);
  }
  byId('reference').hidden = !axis?.steps_per_mm;
  for (const node of form.querySelectorAll('input,button')) node.disabled = disabled;
  for (const node of byId('reference').querySelectorAll('input,button')) node.disabled = disabled;
}

function render() {
  const s = state.status;
  if (!s) return;
  const live = state.connected && s.gpio_ready;
  byId('connection').className = 'connection ' + (live ? 'good' : 'bad');
  byId('connection').lastElementChild.textContent = live ? 'GPIO kết nối' : 'GPIO mất kết nối';
  const notice = lastError || s.error || s.gpio_error;
  byId('notice').hidden = !notice;
  byId('notice').textContent = notice;
  const busy = pending || !state.connected || s.moving || s.scanning;
  const outputDisabled = busy || !live || !s.outputs_allowed;
  for (const [i,axis] of axes.entries()) {
    const row = rows[i];
    row.classList.toggle('active', axis === selected);
    row.cells[0].firstElementChild.setAttribute('aria-pressed', String(axis === selected));
    row.cells[1].textContent = s.positions_mm[axis] ?? '—';
    row.cells[2].textContent = s.pulse_positions[axis];
    row.cells[3].textContent = s.directions[axis] > 0 ? '+' : s.directions[axis] < 0 ? '−' : '—';
  }
  const axis = s.wiring.axes[selected];
  for (const [id,sign] of [['minus','−'],['plus','+']]) {
    byId(id).textContent = sign + ' ' + axisLabels[selected];
    byId(id).disabled = outputDisabled || !axis.step || !axis.dir;
  }
  const result = s.probe;
  byId('axisSignal').textContent = s.active_axis && axes.includes(s.active_axis) ?
    axisLabels[s.active_axis] + ' · Đang phát' : result?.step ?
      result.pulses + ' xung đã đọc lại · ' + result.elapsed_s + ' s' : axis.test_steps + ' xung/lượt';
  for (const [button,key,name,id] of [
    ['cut','cutter_pwm','DC cắt','dcState'], ['servo','servo_pwm','Servo gắp','servoState'],
  ]) {
    const active = s.pwm[key];
    byId(button).disabled = outputDisabled || !s.wiring[key];
    const width = key === 'servo_pwm' ? ' · ' + s.wiring.servo_us + ' µs' : '';
    byId(id).textContent = name + (active == null ? width : ' · PWM ON' + width);
  }
  const sensorRows = Object.entries(inputs).filter(([name]) => s.wiring.inputs[name] != null);
  const currentInputs = sensorRows.map(([name,label]) => {
    const node = document.createElement('li');
    const value = live ? s.switches[name] : null;
    node.textContent = label + ' · ' + (value == null ? '—' : value ? 'ON' : 'OFF');
    node.classList.toggle('signal-on', value === true);
    return node;
  });
  byId('inputs').replaceChildren(...currentInputs);
  byId('inputsSummary').textContent = live ? currentInputs.filter(x => x.classList.contains('signal-on')).length + ' ON' : '—';
  byId('positionHint').textContent = Object.values(s.positions_mm).some(v => v == null) ?
    'Trục chưa đặt mốc giữ nguyên hình học tham chiếu' : 'Vị trí theo xung STEP';
  drawSettings(s, busy);
  byId('camera').querySelector('button').disabled = busy || !s.text_available;
  const v = s.vision;
  byId('visionStatus').textContent = s.scanning ? 'Đang nhận diện…' : v ?
    v.seconds + ' s · ' + v.detections.length + ' mặt nạ' : '';
  byId('preview').hidden = !s.preview_id;
  if (s.preview_id && previewId !== s.preview_id) byId('preview').src = './preview.jpg?v=' + s.preview_id;
  previewId = s.preview_id;
  byId('masks').hidden = !v?.detections.length;
  byId('masks').replaceChildren(...(v?.detections || []).map(d => {
    const item = document.createElement('li');
    const dot = document.createElement('i');
    dot.style.setProperty('--mask-color', d.color);
    item.append(dot, d.label + ' · ' + d.score.toFixed(3));
    return item;
  }));
}

async function refresh() {
  try {
    const response = await fetch('./api/status', {cache:'no-store',signal:AbortSignal.timeout(2500)});
    const data = await response.json();
    if (data.mode !== 'hardware') throw Error('Máy chủ chưa chạy GPIO');
    ingest(data);
    if (owned && data.moving && !document.hidden) api({action:'commission_keepalive',owner}).catch(() => {});
    if (!data.moving && !pending) owned = false;
    if (!startedScene) {
      startedScene = true;
      import('./scene.js').then(({createScene}) => createScene(byId('view'), undefined, component => {
        if (axes.includes(component)) selectAxis(component);
        else if (inputs[component]) {
          byId('settingsTarget').value = component;
          byId('settingsPanel').open = true;
          render();
        }
      })).then(() => { byId('loading').hidden = true; })
        .catch(error => { byId('loading').textContent = 'Mô hình 3D · ' + error.message; });
    }
  } catch (error) {
    state.connected = false;
    if (!state.status) byId('connection').lastElementChild.textContent = error.message;
  }
  render();
  setTimeout(refresh, state.status?.moving ? 80 : 300);
}

refresh();
