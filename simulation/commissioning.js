import {activeStates, axes, labels, state} from './state.js';

const byId = id => document.getElementById(id);
const sensors = {estop:'Dừng khẩn', collision:'Chống va chạm', x_reference:'Mốc khoảng cách X'};
axes.forEach((axis,i) => {
  for (const end of ['min','max']) sensors[axis + '_' + end] = labels[i] + ' ' + end.toUpperCase();
});
delete sensors.circle_x_max;
delete sensors.triangle_x_min;
const components = {machine:'Thiết lập chung', ...Object.fromEntries(axes.map((a,i) => [a, 'Stepper ' + labels[i]])),
  ...sensors, camera:'Camera USB'};
const general = [
  ['enable','Chân ENABLE chung'], ['reference_gap_mm','Khoảng cách tại mốc X (mm)'],
  ['collision_gap_mm','Khoảng cách bảo vệ (mm)'], ['clearance_mm','Khoảng lùi (mm)'],
  ['seek_cap_mm.x','Dò tối đa X (mm)'], ['seek_cap_mm.y','Dò tối đa Y (mm)'],
  ['seek_cap_mm.z','Dò tối đa Z (mm)'], ['search_mm_s','Tốc độ dò (mm/s)'],
  ['latch_mm_s','Tốc độ chạm lại (mm/s)'], ['accel_mm_s2','Gia tốc (mm/s²)'],
  ['repeat_mm','Sai lệch lặp (mm)'], ['axis_timeout_s','Hạn mỗi trục (s)'],
];
export const owner = Array.from(crypto.getRandomValues(new Uint8Array(16)),
  byte => byte.toString(16).padStart(2,'0')).join('');
let selected = 'machine';
let owned = false;
let stops = 0;

export function releaseLease() {
  stops++;
  owned = false;
}
let formKey = '';
let cameraKey = '';
let preview = null;
let send;

export function hasLease() {
  return owned && !document.hidden && activeStates.includes(state.status?.commissioning?.state);
}

export function openComponent(component) {
  if (!(component in components)) return;
  selected = component;
  byId('commissionPart').value = component;
  document.querySelector('[data-pane="calib"]').click();
  byId('commissionPart').scrollIntoView({block:'nearest'});
  if (component === 'camera') send({action:'usb_refresh'});
}

function addField(form, name, label, value) {
  const row = document.createElement('label');
  const input = document.createElement('input');
  input.name = name;
  input.type = 'number';
  input.step = 'any';
  input.value = value ?? '';
  row.append(label, input);
  form.append(row);
}

function fields(wiring) {
  const form = byId('commissionFields');
  const key = selected + JSON.stringify(wiring);
  if (key === formKey) return;
  formKey = key;
  form.replaceChildren();
  if (selected === 'camera') return;
  if (axes.includes(selected)) {
    const entries = [['step','Chân STEP'], ['dir','Chân DIR'], ['steps_per_mm','Xung/mm']];
    for (const [key, label] of entries) addField(form, selected + '.' + key, label, wiring.axes[selected][key]);
    const ratio = document.createElement('button');
    ratio.type = 'button';
    ratio.textContent = 'Tính xung/mm từ quãng đo';
    ratio.onclick = () => {
      const pulses = Number(prompt('Số xung đã phát'));
      if (pulses <= 0 || !Number.isFinite(pulses)) return;
      const mm = Number(prompt('Quãng đường thực đo (mm)'));
      if (mm > 0 && Number.isFinite(mm)) form.elements[selected + '.steps_per_mm'].value = pulses/mm;
    };
    form.append(ratio);
  } else if (selected === 'machine') {
    for (const [key, label] of general) {
      addField(form, key, label, key.includes('.') ? wiring.seek_cap_mm[key.at(-1)] : wiring[key]);
    }
  } else {
    addField(form, selected, 'Chân tín hiệu', wiring.inputs[selected]);
  }
  const save = document.createElement('button');
  save.textContent = 'Lưu cấu hình I/O';
  form.append(save);
}

export function initCommissioning(action) {
  send = action;
  for (const [id, label] of Object.entries(components)) byId('commissionPart').add(new Option(label,id));
  byId('commissionPart').onchange = event => openComponent(event.target.value);
  byId('commissionFields').onsubmit = event => {
    event.preventDefault();
    const changes = Object.fromEntries(Array.from(new FormData(event.target), ([key,value]) =>
      [key, value === '' ? null : Number(value)]));
    send({action:'configure_io', changes});
  };
  const start = async mode => {
    const confirmed = mode !== 'gpio' || confirm('Máy sẽ tự dò sáu trục. Xác nhận bạn đang tại máy, đã kiểm tra chiều và công tắc, vùng chạy trống và có thể dùng nút dừng khẩn tại máy.');
    if (!confirmed) return;
    const before = stops;
    owned = await send({action:'commission_start', mode, owner, confirmed}) && before === stops;
  };
  byId('commissionInputs').onclick = () => start('inputs');
  byId('commissionVirtual').onclick = () => start('virtual');
  byId('commissionReal').onclick = () => start('gpio');
  for (const button of byId('commissionJog').querySelectorAll('button')) {
    button.onclick = () => send({action:'commission_jog', owner, axis:selected,
      delta:Number(button.dataset.jog), unit:button.dataset.unit});
  }
  byId('usbRefresh').onclick = () => send({action:'usb_refresh'});
  byId('usbTest').onclick = () => send({action:'usb_test', path:byId('usbDevice').value || null});
  byId('usbSave').onclick = () => send({action:'usb_save', path:byId('usbDevice').value || null});
}

export function updateCommissioning(status, canStart) {
  const session = status.commissioning;
  const active = activeStates.includes(session?.state);
  if (!active) owned = false;
  const camera = selected === 'camera';
  fields(status.wiring);
  byId('commissionControls').hidden = camera;
  byId('usbControls').hidden = !camera;
  byId('commissionFields').querySelectorAll('input,button').forEach(node => { node.disabled = !canStart || active; });
  byId('commissionInputs').disabled = byId('commissionVirtual').disabled = !canStart || active;
  byId('commissionReal').disabled = !canStart || active || !status.real_motion;
  byId('commissionReal').title = status.real_motion ? '' : 'Chưa bật WS_REAL_MOTION trên Pi';
  byId('commissionJog').hidden = !axes.includes(selected);
  byId('commissionJog').querySelectorAll('button').forEach(button => {
    button.disabled = !state.connected || !owned || session?.state !== 'ready' || state.pending;
  });
  const reading = session?.state === 'inputs';
  const signals = Object.entries(session?.signals || {}).filter(([key,value]) => key === selected || value)
    .map(([key,value]) => (sensors[key] || key) + ' ' + (value ? 'ON' : 'OFF'));
  const phases = {starting:'Đang mở', inputs:'Đọc cảm biến', homing:'Đang dò', ready:'Sẵn sàng',
    jog:'Đang dịch', stopped:'Đã dừng', failed:'Lỗi'};
  byId('commissionDetail').textContent = [
    !camera && !active && !status.gpio_access ? 'Đọc GPIO dùng tiện ích GPIO của Orange Pi.' : '',
    session && (session.mode === 'virtual' ? 'I/O ảo' : 'GPIO thật') + ' · ' + phases[session.state],
    session?.error, session?.state === 'homing' ? session.axis + ' · ' + session.stage : '',
    active && session.enabled ? 'ENABLE ON' : '', reading ? '' : signals.join(' · '),
  ].filter(Boolean).join(' · ');
  const trace = byId('commissionTrace');
  const events = session?.trace || [];
  trace.hidden = camera || !events.length;
  if (!trace.hidden) {
    const lines = events.slice().reverse().map(e => {
      const axis = e.axis ? `${labels[axes.indexOf(e.axis)]} · ${e.pulses} xung` : '';
      return [`#${e.seq} +${e.ms} ms`, axis, e.stage, e.reason].filter(Boolean).join(' · ');
    }).join('\n');
    const log = byId('commissionLog');
    if (log.textContent !== lines) log.textContent = lines;
  }
  const inputs = byId('commissionInputTable');
  inputs.hidden = !reading || camera;
  if (reading) {
    const rows = Object.entries(status.wiring.inputs).filter(([,pin]) => pin != null);
    const key = JSON.stringify([rows,session.signals]);
    if (inputs.dataset.signals !== key) {
      inputs.dataset.signals = key;
      inputs.tBodies[0].replaceChildren(...rows.map(([name,pin]) => {
        const row = document.createElement('tr');
        const value = session.signals[name];
        row.classList.toggle('signal-on', value === true);
        for (const cell of [name === 'circle_x_min' ? 'X MIN' : name === 'triangle_x_max' ? 'X MAX' :
          sensors[name], Math.abs(pin), value == null ? 'Chưa đọc' : value ? 'ON' : 'OFF']) {
          row.insertCell().textContent = cell;
        }
        return row;
      }));
    }
  }
  const table = byId('commissionTable');
  table.hidden = !session || session.mode === 'inputs';
  if (!table.hidden) {
    table.tBodies[0].replaceChildren(...axes.map((axis,i) => {
      const row = document.createElement('tr');
      const range = session.report?.axes[axis];
      for (const value of [labels[i], session.positions[axis]?.toFixed(3) ?? '—', session.pulses[axis],
        range ? range.usable_mm.toFixed(2) + ' / lệch ' + range.error_steps + ' xung' : '—']) {
        row.insertCell().textContent = value;
      }
      return row;
    }));
  }
  if (!camera) return;
  const usb = status.usb_camera;
  const select = byId('usbDevice');
  const key = JSON.stringify([usb.devices,usb.selected]);
  if (key !== cameraKey) {
    cameraKey = key;
    const choice = select.value || usb.selected;
    select.replaceChildren(new Option('Tự chọn nếu có một camera',''));
    for (const item of usb.devices) select.add(new Option(item.name + ' · ' + item.node, item.path));
    if (usb.devices.some(item => item.path === choice)) select.value = choice;
  }
  byId('usbRefresh').disabled = !canStart || active || usb.state === 'busy';
  byId('usbTest').disabled = byId('usbSave').disabled = byId('usbRefresh').disabled || !usb.devices.length;
  byId('usbStatus').textContent = usb.error || (usb.state === 'busy' ? 'Đang chụp ảnh…' :
    [usb.selected && 'Đã lưu ' + usb.selected, !usb.devices.length && 'Pi chưa thấy camera USB'].filter(Boolean).join(' · '));
  const image = byId('usbPreview');
  image.hidden = !usb.preview;
  if (usb.preview && preview !== usb.preview) image.src = './usb-preview.jpg?v=' + usb.preview;
  preview = usb.preview;
}
