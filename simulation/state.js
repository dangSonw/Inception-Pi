export const axes = ['circle_x', 'circle_y', 'circle_z', 'triangle_x', 'triangle_y', 'triangle_z'];
export const labels = ['X cắt', 'Y cắt', 'Z cắt', 'X gắp', 'Y gắp', 'Z gắp'];
export const activeStates = ['starting','inputs','homing','ready','jog'];
export const state = {
  running: true,
  selected: 0,
  status: null,
  connected: false,
  view: 'machine',
  position: null,
  pending: false,
};

export function ingest(status) {
  if (status.mode === 'hardware') {
    state.position = Object.fromEntries(axes.map((axis, i) =>
      [axis, status.positions_mm[axis] ?? status.config.initial_mm[i]]));
    state.position.servo = status.config.servo_open_deg;
    state.connected = true;
    state.status = status;
    return;
  }
  const position = {...status.positions_mm, servo: status.servo_deg};
  const commissioning = activeStates.includes(status.commissioning?.state);
  if (!state.position || (!commissioning && (!state.connected || (!status.moving && status.reason === 'ready')))) {
    state.position = position;
  }
  state.connected = true;
  state.status = status;
}

// Interpolate readings between HTTP updates, without inventing additional steps.
export function interpolate(dt) {
  const status = state.status;
  if (!status || !state.connected || status.mode === 'hardware') return;
  const blend = 1 - Math.exp(-dt / .088);
  for (const key of [...axes, 'servo']) {
    let value = key === 'servo' ? status.servo_deg : status.positions_mm[key];
    const session = status.commissioning;
    if (activeStates.includes(session?.state)) {
      value = session.positions[key];
      if (value == null) continue;
    }
    if (status.calibration?.state === 'running' && key !== 'servo') {
      const progress = status.calibration.positions[axes.indexOf(key)];
      value = progress * status.config.travel_mm[key.at(-1)];
    }
    const delta = value - state.position[key];
    state.position[key] += Math.abs(delta) < .015 || !status.moving ? delta : delta * blend;
  }
}
