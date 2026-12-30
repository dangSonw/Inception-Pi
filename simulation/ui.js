import {state, axes, labels} from './state.js';

const byId = id => document.getElementById(id);
const set = (node, value) => {
  if (node.textContent !== String(value)) node.textContent = value;
};
const put = (id, value) => set(byId(id), value);
const pressed = (node, yes) => node.setAttribute('aria-pressed', String(yes));
const angleText = value => value + '°';
const sign = d => d > 0 ? '+' : '−';
const axisRows = [], jogButtons = [], switches = new Map(), workers = new Map();
const workerNames = {control:'Web giám sát', io:'Firmware I/O ảo', vision:'Thị giác'};
const workerStages = {starting:'Khởi động', ready:'Sẵn sàng', offline:'Đang kết nối lại',
  scanning:'Đọc dữ liệu', image:'Đọc ảnh', model_init:'Nạp mô hình', fixture:'Đọc mẫu',
  inference:'Suy luận NPU', publish:'Tạo mặt nạ'};
const causes = {limit:'Đã chạm công tắc hành trình', collision:'Đã chặn hai dầm tiến sát nhau',
  disconnected:'Đang kết nối lại tiến trình', error:'Chu trình gặp lỗi'};
let lastLog = 0;
let notice = '';
let selectedPane = 'jog';

function button(parent, name, onclick) {
  const control = document.createElement('button');
  control.textContent = name;
  control.onclick = onclick;
  parent.append(control);
  return control;
}

function axisLabel(i) {
  return '<span><i class="' + (i < 3 ? 'circle' : 'triangle') + '"></i>' + labels[i] + '</span>';
}

function selectAxis(i) {
  state.selected = i;
  byId('seekAxis').value = axes[i];
  axisRows.forEach((row, j) => pressed(row, j === i));
  put('axisName', 'Dịch ' + labels[i]);
  update();
}

function inputButton(node, name, send) {
  node.className = 'switch';
  node.innerHTML = '<i class="led"></i><span>OFF</span>';
  node.onclick = () => send({action:'switch', name, enabled:!state.status.forced.includes(name)});
  switches.set(name, node);
}

export function initUI(send) {
  for (const tab of document.querySelectorAll('[data-pane]')) {
    tab.onclick = () => {
      selectedPane = tab.dataset.pane;
      for (const other of document.querySelectorAll('[data-pane]')) {
        const active = other === tab;
        byId(other.dataset.pane).hidden = !active;
        pressed(other, active);
      }
      document.querySelector('.panels').scrollTop = 0;
      update();
    };
  }
  axes.forEach((axis, i) => {
    const row = button(byId('axes'), '', () => selectAxis(i));
    row.className = 'axis-row';
    row.setAttribute('aria-label', 'Chọn ' + labels[i]);
    row.innerHTML = axisLabel(i) + '<span>—</span><span>—</span><span>—</span>';
    axisRows.push(row);
    const input = document.createElement('div');
    input.className = 'input-row';
    input.innerHTML = axisLabel(i);
    for (const side of ['min', 'max']) {
      const toggle = button(input, '');
      toggle.setAttribute('aria-label', labels[i] + ' ' + side.toUpperCase());
      inputButton(toggle, axis + '_' + side, send);
    }
    byId('switches').append(input);
    byId('seekAxis').add(new Option(labels[i], axis));
  });
  inputButton(byId('collision'), 'collision', send);
  byId('seekAxis').onchange = event => selectAxis(axes.indexOf(event.target.value));
  byId('seekMin').onclick = () => send({action:'seek', axis:axes[state.selected], delta:-1});
  byId('seekMax').onclick = () => send({action:'seek', axis:axes[state.selected], delta:1});
  for (const direction of [-1, 1]) {
    for (const mm of [0, 1, 10, 50]) {
      const label = sign(direction) + (mm || '1 xung');
      const btn = button(byId('jogButtons'), label, () => send({
        action:mm ? 'move' : 'pulse', axis:axes[state.selected], delta:direction * (mm || 1),
      }));
      btn.disabled = true;
      btn.title = label + (mm ? ' mm' : '');
      jogButtons.push(btn);
    }
  }
  for (const [name, title] of Object.entries(workerNames)) {
    const row = document.createElement('div');
    row.className = 'worker';
    row.innerHTML = '<div><h3><i class="led"></i>' + title + '</h3><span></span><span></span></div>';
    if (name !== 'control') {
      const reset = button(row, 'Reset', () => send({action:'reset_' + name}));
      reset.setAttribute('aria-label', 'Reset ' + title);
    }
    byId('workers').append(row);
    workers.set(name, row);
  }
  byId('counts').innerHTML = '<small>Đã thả</small>' + [1,2,3].map(i =>
    '<span><i>' + i + '</i><b>0</b></span>').join('');
  for (const id of ['cut','openGrip','closeGrip','run','step']) {
    byId(id).addEventListener('click', () => { byId('fixture').checked = true; });
  }
  byId('cut').onclick = () => send({action:'cut'});
  byId('openGrip').onclick = () => send({action:'servo', state:'open'});
  byId('closeGrip').onclick = () => send({action:'servo', state:'closed'});
  byId('scan').onclick = () => send({action:'scan'});
  const stop = () => send({action:'stop'});
  byId('stop').onclick = stop;
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.repeat && state.connected) stop();
  });
  byId('reset').onclick = () => send({action:'reset'});
  const cycle = action => send({action, bin:Number(byId('bin').value), source:byId('source').value});
  byId('step').onclick = () => cycle('step');
  byId('run').onclick = () => cycle(state.status.cycle.phase === 'running' ? 'pause' : 'cycle');
  byId('source').onchange = update;
  initCalibration(send);
  selectAxis(0);
}

export function message(text) {
  notice = text;
  update();
}

export function modelStatus(text, ok) {
  put('models', text);
  byId('loading').hidden = ok;
  if (!ok) put('loading', text);
}

function cycleUI(status, busy, ready) {
  const {cycle:c} = status;
  const running = c.phase === 'running';
  const paused = c.phase === 'paused';
  const current = c.index + 1 + '/' + c.stages.length;
  const phase = {idle:'Sẵn sàng', running:'Bước ' + current, paused:'Đã dừng ở ' + current,
                 done:'Đã thả · Thùng ' + c.bin, aborted:'Đã dừng'};
  put('phase', state.connected ? phase[c.phase] : 'Mất kết nối');
  if (!byId('stages').children.length) {
    for (const label of c.stages) {
      const item = document.createElement('li');
      item.innerHTML = '<i></i><span></span>';
      item.lastChild.textContent = label;
      byId('stages').append(item);
    }
  }
  Array.from(byId('stages').children).forEach((node, i) => {
    let cls = '';
    if (c.phase !== 'idle') {
      if (i < c.index || c.phase === 'done') cls = 'done';
      else if (i === c.index) cls = c.phase === 'aborted' ? 'failed' : 'current';
    }
    if (node.className !== cls) node.className = cls;
    set(node.firstChild, cls === 'done' ? '✓' : i + 1);
  });
  for (const id of ['bin', 'source']) {
    const el = byId(id);
    el.disabled = running || paused || busy;
    if (running || paused) el.value = c[id];
  }
  byId('samOption').disabled = !status.sam_available;
  const valid = (status.sam_available || byId('source').value === 'fixture') &&
                status.workers.vision.state === 'ready' && status.piece.state !== 'held';
  const canStart = ready && !busy && (paused || valid);
  byId('step').disabled = !canStart;
  put('step', paused ? 'Bước tiếp' : 'Từng bước');
  byId('run').disabled = running ? c.single || state.pending || !state.connected : !canStart;
  const play = byId('run').firstChild;
  play.classList.toggle('pause', running);
  set(play.nextSibling, running ? (c.single ? 'Đang chạy' : 'Dừng sau bước') : paused ? 'Chạy tiếp' : 'Chạy 1 lượt');
}

function updateAxes(s, canJog) {
  const idx = state.selected;
  const kind = axes[idx].slice(-1);
  put('range', '0–' + s.config.travel_mm[kind] + ' mm · ' + s.config.steps_per_mm[kind] + ' xung/mm');
  const operation = {move:labels[s.axis] + ' ' + sign(s.direction), cut:'Đang cắt', plunge:'Cắt · Z+',
                     servo:'Xoay servo', stop:'Đang dừng', scan:'Đọc mẫu'};
  put('motion', !state.connected || !s.connected ? 'Mất kết nối' :
      s.calibration?.state === 'running' ? 'Đo ' + s.calibration.axis : operation[s.operation] || (s.reason === 'stopped' ? 'Đã dừng' : 'Đứng yên'));
  axisRows.forEach((node, i) => {
    const key = axes[i];
    node.classList.toggle('motion', ['move','plunge'].includes(s.operation) && s.axis === i);
    set(node.children[1], s.positions_mm[key].toFixed(1));
    set(node.children[2], s.pulses[key]);
    set(node.children[3], s.directions[key] ? sign(s.directions[key]) : '·');
  });
  for (const btn of jogButtons) btn.disabled = !canJog;
  const duration = String(s.config.cutter_ms / 1000).replace('.', ',');
  put('cut', 'Quay ' + duration + ' s');
  put('dc', s.dc_on ? 'Đang quay' : 'Tắt');
  byId('dc').classList.toggle('on', s.dc_on);
  byId('cut').disabled = !canJog;
  const opened = s.servo_deg === s.config.servo_open_deg;
  const closed = s.servo_deg === s.config.servo_closed_deg;
  put('angle', angleText(s.servo_deg) + (opened ? ' · Mở' : closed ? ' · Đóng' : ''));
  pressed(byId('openGrip'), opened);
  pressed(byId('closeGrip'), closed);
  byId('openGrip').disabled = !canJog || opened;
  byId('closeGrip').disabled = !canJog || closed;
}

function updateSwitches(s, canJog) {
  const onCount = Object.values(s.switches).filter(Boolean).length;
  put('lit', onCount);
  byId('lit').classList.toggle('active', onCount > 0);
  put('switchCount', onCount + ' / 13');
  for (const [name, btn] of switches) {
    const on = s.switches[name], forced = s.forced.includes(name);
    btn.classList.toggle('on', on);
    pressed(btn, forced);
    btn.disabled = !state.connected || state.pending || s.calibration?.state === 'running';
    const prefix = name === 'collision' ? 'Chống va chạm · ' : '';
    set(btn.lastChild, prefix + (forced ? 'Ép ON' : on ? 'ON' : 'OFF'));
  }
  put('minGap', 'ΔX ≥ ' + s.config.collision_gap_mm + ' mm');
  byId('seekMin').disabled = byId('seekMax').disabled = !canJog;
  put('inputHint', s.forced.length ? 'Đang ép ' + s.forced.length + ' tín hiệu.' :
    'Trục dừng tại công tắc hoặc khi hai dầm đạt khoảng cách tối thiểu.');
}

function initCalibration(send) {
  byId('calForm').onsubmit = event => {
    event.preventDefault();
    const distances = {};
    for (const axis of 'xyz') distances[axis] = byId('span'+axis.toUpperCase()).valueAsNumber;
    send({action:'calibrate', distances});
  };
  byId('applyCal').onclick = () => send({action:'use_trial'});
  byId('restoreCal').onclick = () => send({action:'restore_dimensions'});
  byId('readCal').onclick = () => send({action:'use_hardware'});
  for (const label of labels) {
    const tr = byId('calRows').insertRow();
    tr.insertCell().textContent = label;
    for (let col=0; col<3; col++) tr.insertCell();
  }
}

function updateCalibration(s, canJog) {
  const c = s.calibration;
  const disable = !canJog || s.scanning || s.forced.length > 0 || s.piece.state === 'held';
  const waiting = c?.state === 'running';
  for (const axis of 'xyz') {
    const input = byId('span'+axis.toUpperCase());
    if (!input.dataset.set) {
      input.value = (s.config.travel_mm[axis]+6).toFixed(1);
      input.dataset.set = '1';
    }
    input.disabled = waiting;
  }
  const states = {running:'Đang đo', ready:'Đã đo', stopped:'Đã dừng', failed:'Lỗi đo'};
  put('calState', states[c?.state] || 'Sẵn sàng');
  byId('calProgress').value = c?.finished ?? 0;
  const progress = waiting ? c.axis+' · '+c.step+' · '+c.finished+'/12' : '';
  const hint = s.forced.length ? 'Vào Công tắc và bỏ ép ON trước khi đo.' :
    s.piece.state === 'held' ? 'Thả vật trước khi đo.' : '';
  put('calStep', hint || c?.error || progress || (c?.report ?
    'Đã chạm lại 6 trục. Kiểm tra số đo trước khi áp dụng.' :
    'Hai dầm X về hai phía. Dò chậm lần hai để kiểm tra độ lặp.'));
  axes.forEach((axis, i) => {
    const cells = byId('calRows').rows[i].cells;
    const result = c?.report?.axes[axis];
    set(cells[1], s.config.travel_mm[axis.at(-1)].toFixed(1));
    set(cells[2], result ? result.usable_mm.toFixed(1) : '—');
    set(cells[3], result ? (result.error_steps/result.steps_per_mm).toFixed(2) : '—');
  });
  byId('measure').disabled = disable;
  byId('applyCal').disabled = disable || !c?.report;
  byId('restoreCal').disabled = disable || !s.has_profile;
  byId('readCal').hidden = !s.has_hardware_measurement;
  byId('readCal').disabled = disable;
  put('actualInfo', s.has_hardware_measurement ? 'Đã có số đo GPIO trên Pi. Có thể dùng để cập nhật mô hình.' :
      'Chưa có số đo GPIO. Chạy hiệu chuẩn tại máy sau khi khai báo chân và hệ số xung/mm.');
}

function updateSystem(s) {
  const mem = s.memory;
  if (mem) put('memory', 'RAM ' + (mem.used / 2**30).toFixed(1) + ' / ' + (mem.total / 2**30).toFixed(1) + ' GiB');
  for (const [name, row] of workers) {
    const w = s.workers[name];
    row.classList.toggle('good', !!w.pid && state.connected && w.state !== 'starting');
    row.classList.toggle('bad', !w.pid || !state.connected);
    const description = workerStages[w.state] || w.state;
    const lines = row.querySelectorAll('span');
    set(lines[0], 'CPU ' + w.cores.join('–') + ' · PID ' + (w.pid || '—') + ' · ' + description);
    const cpu = w.cpu == null ? '—' : w.cpu + '%';
    const ram = w.rss == null ? '—' : Math.round(w.rss / 2**20) + ' MB';
    const count = name === 'control' ? '' : ' · ' + w.restarts + ' lần reset';
    set(lines[1], cpu + ' CPU · ' + ram + count);
    if (name !== 'control') row.lastChild.disabled = !state.connected || state.pending || !w.pid;
  }
  byId('scan').disabled = !state.connected || state.pending || s.moving || s.scanning ||
    !s.sam_available || s.cycle.phase === 'paused' || s.workers.vision.state !== 'ready';
  const v = s.vision;
  let text = s.sam_available ? 'SAM tách vật trên ảnh có sẵn. Bạn chọn thùng đích ở thanh chu trình.' :
    'Cần NPU, ảnh mẫu, mô hình SAM và đủ RAM để chạy.';
  if (s.scanning) text = workerStages[s.workers.vision.state] || 'Đang xử lý…';
  else if (s.workers.vision.error) text = s.workers.vision.error;
  else if (v?.source === 'sam') {
    text = 'Nhãn mẫu “' + v.label + '” · ' + v.seconds + ' s · ' + v.pixels + ' px · Tâm (' + v.cx + ', ' + v.cy + ')';
  }
  put('visionText', text);
  const preview = byId('preview');
  preview.hidden = !(s.preview_id && v?.source === 'sam');
  if (!preview.hidden && preview.dataset.seq !== String(s.preview_id)) {
    preview.src = './preview.jpg?v=' + s.preview_id;
    preview.dataset.seq = s.preview_id;
  }
  const recent = s.events.at(-1);
  if (recent?.id === lastLog) return;
  lastLog = recent?.id;
  byId('events').replaceChildren(...s.events.slice().reverse().map(entry => {
    const li = document.createElement('li');
    const time = document.createElement('time');
    time.textContent = entry.time;
    li.append(time, entry.text);
    return li;
  }));
}

export function update() {
  const s = state.status;
  const online = state.connected && s?.connected;
  const link = byId('connection');
  link.className = 'connection ' + (online ? 'good' : 'bad');
  set(link.lastChild, online ? 'Đã kết nối' : !s && !notice ? 'Đang kết nối' : 'Mất kết nối');
  byId('stop').disabled = !state.connected;
  const error = notice || (s && !state.connected ? 'Mất kết nối Pi · Đang thử lại' :
    s?.error || causes[s?.reason] || '');
  byId('alert').hidden = !error;
  put('alert', error);
  if (!s) return;
  const busy = s.moving || state.pending;
  const canJog = online && !busy && !['running','paused'].includes(s.cycle.phase);
  byId('reset').disabled = !state.connected || state.pending || s.calibration?.state === 'running';
  const probe = s.calibration?.state === 'running' ? s.calibration : null;
  const gap = probe ? probe.gap_mm : s.gap_mm;
  set(byId('gap').firstElementChild, gap.toFixed(1));
  byId('gap').classList.toggle('blocked', s.switches.collision);
  byId('counts').querySelectorAll('b').forEach((el, i) => set(el, s.counts[i]));
  cycleUI(s, busy, online);
  updateAxes(s, canJog);
  updateSwitches(s, canJog);
  if (selectedPane === 'calib') updateCalibration(s, canJog);
  if (selectedPane === 'system') updateSystem(s);
  const entry = s.events.at(-1);
  byId('lastEvent').className = error ? 'bad' : 'good';
  if (entry) set(byId('lastEvent').lastChild, entry.time + '  ·  ' + entry.text);
}
