// 前端行为测试：3D 数字孪生接口、滑块与虚影联动、预设点位、7.4V 主臂只读挂载、
// 安全跟随门禁与离线 3D 轨迹预览。
// 环境：Node.js VM + 轻量 DOM/API 夹具；不是真实浏览器渲染，也不是真机或串口测试。
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const root = require('node:path').resolve(__dirname, '../release_win11');
const tests = [];
const clone = x => structuredClone(x);
const plain = x => JSON.parse(JSON.stringify(x));
const flush = async () => { for (let n = 0; n < 12; n++) await new Promise(setImmediate); };

class Element {
  constructor(doc, tag = 'div', attrs = {}) {
    this.doc = doc; this.tagName = tag; this.children = []; this.parent = null;
    this.listeners = {}; this.dataset = {}; this.id = ''; this.value = '';
    this.textContent = ''; this.className = ''; this.hidden = false;
    this.disabled = false; this.checked = false;
    for (const [key, value] of Object.entries(attrs)) {
      if (key === 'class') this.className = value;
      else if (key.startsWith('data-')) this.dataset[key.slice(5)] = value;
      else this[key] = value;
    }
    if (doc) doc.nodes.push(this);
  }
  addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); }
  emit(type, event = {}) { return Promise.all((this.listeners[type] || []).map(f => f(event))); }
  append(...nodes) { for (const node of nodes) { node.parent = this; this.children.push(node); } }
  prepend(node) { node.parent = this; this.children.unshift(node); }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); this.value = nodes[0]?.value || ''; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this); }
  get lastElementChild() { return this.children[this.children.length - 1]; }
  get options() { return this.children; }
  set innerHTML(html) { parse(this.doc, html, this); }
}
function parse(doc, html, parent) {
  for (const match of html.matchAll(/<([a-z][\w-]*)\b([^>]*)>/g)) {
    const attrs = {};
    for (const attr of match[2].matchAll(/([\w-]+)(?:="([^"]*)")?/g)) attrs[attr[1]] = attr[2] === undefined ? true : attr[2];
    const node = new Element(doc, match[1], attrs);
    if (parent) parent.append(node);
  }
}

function environment() {
  const doc = {
    nodes: [], listeners: {}, hidden: false, focused: true,
    createElement(tag) { return new Element(this, tag); },
    createTextNode(text) { const el = new Element(this, '#text'); el.textContent = text; return el; },
    getElementById(id) { return this.nodes.find(x => x.id === id) || null; },
    querySelectorAll(selector) { assert.equal(selector, '.jog'); return this.nodes.filter(x => x.className.split(' ').includes('jog')); },
    hasFocus() { return this.focused; },
    addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); },
    emit(type, event = {}) { for (const f of this.listeners[type] || []) f(event); },
  };

  const viewerCalls = [];
  let previewHandle = null;
  const win = {
    listeners: {},
    addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); },
    emit(type, event = {}) { for (const f of this.listeners[type] || []) f(event); },
    SO101Viewer: {
      setLivePose(raw, limits, label) { viewerCalls.push({name: 'setLivePose', raw, limits, label}); },
      setGhostPose(raw, limits, visible, label) { viewerCalls.push({name: 'setGhostPose', raw, limits, visible, label}); },
      setLeaderPose(raw, limits, visible) { viewerCalls.push({name: 'setLeaderPose', raw, limits, visible}); },
      setSourceMode(mode) { viewerCalls.push({name: 'setSourceMode', mode}); },
      setLayoutMode(mode) { viewerCalls.push({name: 'setLayoutMode', mode}); },
      setGhostVisible(visible) { viewerCalls.push({name: 'setGhostVisible', visible}); },
      setCameraView(view) { viewerCalls.push({name: 'setCameraView', view}); },
      playPreviewFrames(frames, limits, onProgress, onDone) {
        viewerCalls.push({name: 'playPreviewFrames', frames, limits});
        previewHandle = {onProgress, onDone};
        return true;
      },
      stopPreview() { viewerCalls.push({name: 'stopPreview'}); return true; },
      getDebugState() { return {ready: true, webgl: true, meshesLoaded: 13, meshesTotal: 13, framesRendered: 0, liveRaw: null, ghostRaw: null, tcpMm: null, layoutMode: 'side_by_side', sideBySideActive: false}; },
    },
  };

  parse(doc, fs.readFileSync(root + '/static/index.html', 'utf8'));

  const jointNames = ['shoulder_pan','shoulder_lift','elbow_flex','wrist_flex','wrist_roll','gripper'];
  const motors = jointNames.map((name, index) => ({name, id:index+1, model:777, raw:2048, encoder_deg:180,
    torque_enabled:0, homing_offset:index-3, min_angle_limit:512, max_angle_limit:3584, operating_mode:0}));
  const leaderMotors = jointNames.map((name, index) => ({name, id:index+1, model:777, raw:2100 + index,
    torque_enabled:0, homing_offset:0, min_angle_limit:0, max_angle_limit:4095, operating_mode:0}));

  const data = {
    connected:false, armed:false, estop_latched:false, mode:'disconnected', busy:false, error:'', port:'', motors:[],
    limits:{ready:false, reason:'没有已确认的软件限位', joints:[]}, motion_ready:false, motion_block_reason:'没有已确认的软件限位',
    recording:{active:false, samples:0}, playback:{active:false, paused:false, index:0, total:0},
    settings:{max_velocity_deg_s:15, max_acceleration_deg_s2:30, soft_start_s:3},
    last_unload_verified:null, last_unload_error:'', feedback_age_s:0,
    leader:{connected:false, read_only:true, port:'', error:'', motors:[], feedback_age_s:null},
    teleop:{follow_enabled:false, ready:false, block_reason:'请先挂载 7.4V 只读主臂并使能 12V 从臂', offset_raw:null, clamped_joints:[]},
    presets:[
      {id:'builtin_center', name:'标准中位', raw:[2048,2048,2048,2048,2048,2048], builtin:true},
      {id:'builtin_rest', name:'收拢待机', raw:[2048,1600,2600,2200,2048,1950], builtin:true},
      {id:'builtin_inspect', name:'前探观察', raw:[2048,2320,1780,1920,2048,2300], builtin:true},
      {id:'builtin_grip_open', name:'中位张爪', raw:[2048,2048,2048,2048,2048,2500], builtin:true},
      {id:'builtin_grip_close', name:'中位合爪', raw:[2048,2048,2048,2048,2048,1850], builtin:true},
    ],
  };

  const calls = []; const intervals = {};
  const recordings = [{
    id: 'b'.repeat(32), name: '取放料演示', samples: 3,
    frames: [
      {t: 0.0, positions: [2048, 2048, 2048, 2048, 2048, 2048]},
      {t: 0.5, positions: [2048, 2200, 1900, 2048, 2048, 2300]},
      {t: 1.0, positions: [2048, 1600, 2600, 2200, 2048, 1950]},
    ],
  }];
  let statusGate = null;

  function release(clear = true) {
    data.armed = false; data.busy = false; data.motors.forEach(m => { m.torque_enabled = 0; });
    data.last_unload_verified = data.connected;
    data.last_unload_error = data.connected ? '' : '未连接，无法确认卸力；请在现场检查供电';
    if (clear) data.playback = {active:false, paused:false, index:0, total:0};
  }

  async function fetch(url, init) {
    calls.push({url, init: clone({...init, signal: undefined}), body: init.body ? JSON.parse(init.body) : undefined});
    let payload;
    if (init.method === 'GET') {
      if (url === '/api/status') {
        payload = {ok:true, state: clone(data), csrf_token:'test-csrf-token'};
        if (statusGate) { const hold = statusGate; statusGate = null; await hold.promise; }
      } else if (url === '/api/ports') {
        payload = {ok:true, ports:[{device:'COM17', description:'in-memory fixture'}, {device:'COM18', description:'leader fixture'}]};
      } else if (url === '/api/recordings') {
        payload = {ok:true, recordings: recordings.map(r => ({id:r.id, name:r.name, samples:r.samples}))};
      } else if (url.indexOf('/api/recordings/') === 0) {
        const id = decodeURIComponent(url.slice('/api/recordings/'.length));
        const record = recordings.find(r => r.id === id);
        if (!record) throw Error('unknown recording ' + id);
        payload = {ok:true, recording: {id:record.id, name:record.name}, frames: clone(record.frames)};
      } else throw Error('Unexpected GET ' + url);
    } else {
      assert.equal(init.headers['X-SO101-Token'], 'test-csrf-token');
      const body = JSON.parse(init.body); assert.equal(typeof body.client_id, 'string');
      let result = {};
      if (url === '/api/connect') { data.connected = true; data.port = 'COM17'; data.motors = clone(motors); }
      else if (url === '/api/disconnect') { release(); data.connected = false; }
      else if (url === '/api/arm') { assert.equal(body.confirm, true); assert(data.motion_ready); data.armed = true; data.motors.forEach(m => { m.torque_enabled = 1; }); data.last_unload_verified = null; }
      else if (url === '/api/estop') { data.estop_latched = true; release(); data.teleop.follow_enabled = false; }
      else if (url === '/api/reset-estop') { data.estop_latched = false; data.error = ''; }
      else if (url === '/api/disarm' || url === '/api/stop') { release(); data.teleop.follow_enabled = false; }
      else if (url === '/api/heartbeat') { assert(data.armed); }
      else if (url === '/api/jog' || url === '/api/target') { assert(data.armed); data.busy = true; }
      else if (url === '/api/snapshot') { result = {path:'data/snapshots/snapshot_new.json', name:'snapshot_new.json'}; }
      else if (url === '/api/record/start') { assert(!data.armed); data.recording = {active:true, name:body.name, samples:5}; }
      else if (url === '/api/record/stop') { recordings.push({id:'c'.repeat(32), name:data.recording.name, samples:5, frames:[]}); data.recording = {active:false}; }
      else if (url === '/api/play') { assert(data.armed); data.playback = {active:true, paused:false, index:0, total:5}; data.busy = true; }
      else if (url === '/api/pause') { release(false); data.playback.active = false; data.playback.paused = true; }
      else if (url === '/api/resume') { assert(data.armed); assert(data.playback.paused); data.playback.paused = false; data.playback.active = true; data.busy = true; }
      else if (url === '/api/leader/connect') {
        assert.equal(typeof body.port, 'string'); assert(body.port); assert.notEqual(body.port, data.port);
        data.leader = {connected:true, read_only:true, port:body.port, error:'', motors:clone(leaderMotors), feedback_age_s:0.1};
      } else if (url === '/api/leader/disconnect') {
        data.leader.connected = false; data.leader.motors = []; data.leader.port = '';
        data.teleop.follow_enabled = false; data.teleop.ready = false;
      } else if (url === '/api/teleop/follow') {
        if (body.enabled) { assert(data.leader.connected); assert(data.armed); assert(data.teleop.ready); assert(!data.estop_latched); }
        data.teleop.follow_enabled = !!body.enabled;
      } else if (url === '/api/presets/save') {
        assert.equal(typeof body.name, 'string'); assert(body.name);
        assert.equal(body.positions.length, 6);
        const id = 'custom_' + (data.presets.length + 1);
        data.presets.push({id, name:body.name, raw:body.positions.slice(), builtin:false});
        result = {preset_id:id};
      } else if (url === '/api/presets/delete') {
        const index = data.presets.findIndex(p => p.id === body.preset_id);
        assert(index >= 0); assert(!data.presets[index].builtin);
        data.presets.splice(index, 1);
      } else throw Error('Unexpected POST ' + url);
      payload = {ok:true, result, state:clone(data), ...result};
    }
    return {ok:true, status:200, json: async () => clone(payload)};
  }

  const ctx = {document:doc, window:win, console, fetch, crypto:{randomUUID:() => 'fixture-client'},
    sessionStorage:{getItem:() => null, setItem:() => {}}, AbortController,
    Option:function(text, value){ const el = new Element(null, 'option'); el.textContent = text; el.value = value; return el; },
    Date, Math, Number, String, JSON, Promise, Error, RegExp, setTimeout, clearTimeout,
    setInterval:(fn, period) => { intervals[period] = fn; return period; }, clearInterval:() => {}};

  vm.runInNewContext(fs.readFileSync(root + '/static/app.js', 'utf8'), ctx, {filename:'release_win11/static/app.js'});

  const el = id => { const node = doc.getElementById(id); assert(node, 'Missing DOM id ' + id); return node; };
  const posts = url => calls.filter(x => x.url === url && x.init.method === 'POST');
  const gets = url => calls.filter(x => x.url === url && x.init.method === 'GET');
  const lastViewer = name => { const list = viewerCalls.filter(c => c.name === name); return list.length ? list[list.length - 1] : null; };

  return {doc, win, data, calls, intervals, el, viewerCalls, posts, gets, lastViewer,
    get previewHandle() { return previewHandle; },
    async click(id) { assert(!el(id).disabled, id + ' disabled'); await el(id).emit('click'); await flush(); },
    async checkArm() { el('armConfirm').checked = true; await el('armConfirm').emit('change'); },
    async poll() { await intervals[500](); await flush(); },
    async allowMotion() {
      data.motion_ready = true; data.motion_block_reason = '';
      data.limits = {ready:true, reason:'', joints: jointNames.map((name, i) => ({name, id:i+1, min:512, max:3584}))};
      await intervals[500](); await flush();
    },
    holdStatus(gate) { statusGate = gate; },
  };
}

(async () => {
  const e = environment();
  await flush();

  // ---- 1. 启动阶段：只读三支 GET，零 POST，视口可选调用 ----
  assert.equal(e.calls.filter(x => x.init.method === 'POST').length, 0);
  const startupGets = e.calls.map(x => x.url).sort();
  assert.deepEqual(startupGets, ['/api/ports', '/api/recordings', '/api/status']);
  assert.equal(e.doc.querySelectorAll('.jog').length, 12);
  assert(e.el('teleopFollowToggle').disabled);
  assert(e.el('teleopFollowToggle').checked === false);
  assert(e.el('leaderBadge').textContent.includes('主臂未挂载'));
  assert(e.lastViewer('setLivePose').raw === null);
  assert(e.lastViewer('setLeaderPose').raw === null);
  assert.equal(e.lastViewer('setLayoutMode').mode, 'side_by_side');
  assert(e.el('layoutSideBySideBtn').className.includes('active-view'));
  assert(!e.el('layoutOverlayBtn').className.includes('active-view'));
  // 默认并排待机即应展示两台 SO-101（左 7.4V 主臂 / 右 12V 从臂），无需先连接串口。
  assert.equal(e.el('layoutModeLabel').textContent, '并排（左 7.4V 主臂 / 右 12V 从臂）');
  assert(!e.viewerCalls.some(c => c.name === 'playPreviewFrames'));
  tests.push('startup: only status/ports/recordings GET, zero POST, optional viewer calls, follow gate closed');

  // ---- 2. 滑块与目标框双向联动，只更新虚影，不发串口 ----
  const before = e.calls.length;
  e.el('slider-0').value = '2600';
  await e.el('slider-0').emit('input');
  await flush();
  assert.equal(e.el('target-0').value, '2600');
  assert.equal(e.el('slider-value-0').textContent, '2600');
  let ghost = e.lastViewer('setGhostPose');
  assert.equal(ghost.raw[0], 2600);
  assert.equal(ghost.raw.length, 6);
  assert.equal(ghost.visible, true);

  e.el('target-1').value = '1900';
  await e.el('target-1').emit('input');
  await flush();
  assert.equal(e.el('slider-1').value, '1900');
  assert.equal(e.el('slider-value-1').textContent, '1900');
  ghost = e.lastViewer('setGhostPose');
  assert.equal(ghost.raw[0], 2600);
  assert.equal(ghost.raw[1], 1900);

  e.el('ghostToggle').checked = false;
  await e.el('ghostToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setGhostPose').visible, false);
  e.el('ghostToggle').checked = true;
  await e.el('ghostToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setGhostPose').visible, true);

  await e.click('viewSideBtn');
  assert.equal(e.lastViewer('setCameraView').view, 'side');
  e.el('sourceSelect').value = 'leader';
  await e.el('sourceSelect').emit('change');
  await flush();
  assert.equal(e.lastViewer('setSourceMode').mode, 'leader');
  e.el('sourceSelect').value = 'auto';
  await e.el('sourceSelect').emit('change');
  await flush();

  assert.equal(e.calls.length, before, '滑块、虚影、视角与显示源切换不得产生任何请求');
  assert.equal(e.posts('/api/target').length, 0);
  assert.equal(e.posts('/api/jog').length, 0);
  tests.push('sliders and target inputs sync both ways and only drive the 3D ghost; view and source switches send no request');

  // ---- 3. 预设点位：应用只填目标与虚影 ----
  assert.equal(e.el('presetButtons').children.length, 5);
  const restButton = e.el('presetButtons').children.find(b => b.dataset.presetId === 'builtin_rest');
  assert(restButton, 'missing builtin_rest button');
  await restButton.emit('click');
  await flush();
  assert.deepEqual([0,1,2,3,4,5].map(i => e.el('target-' + i).value), ['2048','1600','2600','2200','2048','1950']);
  assert.equal(e.el('slider-1').value, '1600');
  assert.equal(e.el('presetSelect').value, 'builtin_rest');
  assert.deepEqual(plain(e.lastViewer('setGhostPose').raw), [2048,1600,2600,2200,2048,1950]);
  assert.equal(e.posts('/api/target').length, 0);
  assert.equal(e.posts('/api/arm').length, 0);
  assert(e.el('presetMoveBtn').disabled, '未使能时不得允许执行预设');
  assert(e.el('deletePresetBtn').disabled, '内置预设不得可删除');
  tests.push('preset apply fills targets, sliders and ghost without any serial write; execution stays gated');

  // ---- 4. 连接从臂：读回、预设保存与删除 ----
  await e.click('connectBtn');
  assert.equal(e.el('joint-raw-0').textContent, 'raw 2048');
  assert.equal(e.el('slider-0').min, '0');
  await e.allowMotion();
  assert.equal(e.el('slider-0').min, '512');
  assert.equal(e.el('slider-0').max, '3584');

  e.el('presetNameInput').value = '取料位';
  await e.click('savePresetBtn');
  const saveCall = e.posts('/api/presets/save')[0];
  assert(saveCall, 'save preset POST missing');
  assert.equal(saveCall.body.name, '取料位');
  assert.deepEqual(saveCall.body.positions, [2048,2048,2048,2048,2048,2048]);
  assert.equal(e.el('presetNameInput').value, '');
  assert.equal(e.el('presetButtons').children.length, 6);
  const customId = 'custom_6';
  assert(e.el('presetButtons').children.some(b => b.dataset.presetId === customId));

  e.el('presetSelect').value = customId;
  await e.el('presetSelect').emit('change');
  await flush();
  assert(!e.el('deletePresetBtn').disabled);
  await e.click('deletePresetBtn');
  assert.equal(e.posts('/api/presets/delete').length, 1);
  assert.equal(e.posts('/api/presets/delete')[0].body.preset_id, customId);
  assert.equal(e.el('presetButtons').children.length, 5);

  e.el('presetSelect').value = 'builtin_center';
  await e.el('presetSelect').emit('change');
  await flush();
  assert(e.el('deletePresetBtn').disabled, '内置预设必须保持不可删除');
  tests.push('preset save writes current readback and delete only removes custom presets');

  // ---- 5. 软启动执行预设需要明确使能 ----
  e.el('presetSelect').value = 'builtin_inspect';
  await e.el('presetSelect').emit('change');
  await flush();
  assert(e.el('presetMoveBtn').disabled);
  await e.checkArm();
  await e.click('armBtn');
  assert(!e.el('presetMoveBtn').disabled);
  await e.click('presetMoveBtn');
  const targetCall = e.posts('/api/target')[0];
  assert(targetCall, 'preset move must post /api/target');
  assert.deepEqual(targetCall.body.positions, [2048,2320,1780,1920,2048,2300]);
  tests.push('preset execution requires explicit arm and goes through the soft-start target path');

  // ---- 6. 7.4V 主臂只读挂载、断开与双臂 3D 同步 ----
  assert.equal(e.el('leaderConnectBtn').disabled, false);
  e.el('leaderPortSelect').value = 'COM18';
  await e.click('leaderConnectBtn');
  assert.equal(e.posts('/api/leader/connect').length, 1);
  assert.equal(e.posts('/api/leader/connect')[0].body.port, 'COM18');
  assert.equal(e.data.leader.read_only, true);
  assert(e.el('leaderStatusBadge').textContent.includes('只读已挂载'));
  assert(e.el('leaderBadge').textContent.includes('主臂只读'));
  assert.equal(e.el('joint-leader-0').hidden, false);
  assert.equal(e.el('joint-leader-0').textContent, '主臂只读 raw 2100');
  const leaderPose = e.lastViewer('setLeaderPose');
  assert.deepEqual(plain(leaderPose.raw), [2100,2101,2102,2103,2104,2105]);
  assert.equal(leaderPose.visible, true);
  assert.deepEqual(plain(e.lastViewer('setLivePose').raw), [2048,2048,2048,2048,2048,2048]);
  assert.equal(e.lastViewer('setLayoutMode').mode, 'side_by_side');
  assert.equal(e.el('layoutModeLabel').textContent, '并排（左 7.4V 主臂 / 右 12V 从臂）');
  assert(e.el('layoutSideBySideBtn').className.includes('active-view'));
  assert(!e.el('layoutOverlayBtn').className.includes('active-view'));

  const callsBeforeLayout = e.calls.length;
  await e.click('layoutOverlayBtn');
  assert.equal(e.lastViewer('setLayoutMode').mode, 'overlay');
  assert(e.el('layoutOverlayBtn').className.includes('active-view'));
  assert(!e.el('layoutSideBySideBtn').className.includes('active-view'));
  assert.equal(e.el('layoutModeLabel').textContent, '叠合（同轴对比）');
  await e.click('layoutSideBySideBtn');
  assert.equal(e.lastViewer('setLayoutMode').mode, 'side_by_side');
  assert(e.el('layoutSideBySideBtn').className.includes('active-view'));
  assert(!e.el('layoutOverlayBtn').className.includes('active-view'));
  assert.equal(e.el('layoutModeLabel').textContent, '并排（左 7.4V 主臂 / 右 12V 从臂）');
  assert.equal(e.calls.length, callsBeforeLayout, '并排/叠合切换不得产生任何网络请求');

  const leaderWrites = e.calls.filter(x => x.init.method === 'POST' && /leader/.test(x.url) && x.url !== '/api/leader/connect' && x.url !== '/api/leader/disconnect');
  assert.equal(leaderWrites.length, 0, '主臂不得出现任何写入型请求');

  await e.click('leaderDisconnectBtn');
  assert.equal(e.posts('/api/leader/disconnect').length, 1);
  assert.equal(e.el('joint-leader-0').hidden, true);
  assert.equal(e.lastViewer('setLeaderPose').raw, null);
  assert.equal(e.lastViewer('setLeaderPose').visible, false);
  // 主臂断开后回到并排待机，仍然显示两台参考臂，而不是只剩一台。
  assert.equal(e.el('layoutModeLabel').textContent, '并排（左 7.4V 主臂 / 右 12V 从臂）');
  tests.push('leader mounts read-only, drives the 3D reference arm, toggles side-by-side/overlay with zero network calls and unmounts without any leader write');

  // ---- 7. 安全跟随门禁 ----
  assert(e.el('teleopFollowToggle').disabled);
  e.el('teleopFollowToggle').checked = true;
  await e.el('teleopFollowToggle').emit('change');
  await flush();
  assert.equal(e.el('teleopFollowToggle').checked, false, '未就绪时不得允许勾选跟随');
  assert.equal(e.posts('/api/teleop/follow').length, 0);

  await e.click('leaderConnectBtn');
  e.data.teleop.ready = true;
  await e.poll();
  assert.equal(e.el('teleopFollowToggle').disabled, false);
  e.el('teleopFollowToggle').checked = true;
  await e.el('teleopFollowToggle').emit('change');
  await flush();
  const enableCall = e.posts('/api/teleop/follow')[0];
  assert(enableCall, 'follow enable POST missing');
  assert.equal(enableCall.body.enabled, true);
  assert.equal(e.data.teleop.follow_enabled, true);
  assert.equal(e.el('teleopFollowToggle').checked, true);
  assert(e.el('followBadge').textContent.includes('跟随中'));

  await e.click('estopBtn');
  await flush();
  const afterEstop = e.posts('/api/teleop/follow');
  assert(afterEstop.length >= 2, '急停必须自动关闭跟随');
  assert.equal(afterEstop[afterEstop.length - 1].body.enabled, false);
  assert.equal(e.el('teleopFollowToggle').checked, false);
  assert.equal(e.data.teleop.follow_enabled, false);

  await e.click('resetEstopBtn');
  await e.checkArm();
  await e.click('armBtn');
  e.el('teleopFollowToggle').checked = true;
  await e.el('teleopFollowToggle').emit('change');
  await flush();
  assert.equal(e.data.teleop.follow_enabled, true);
  const followCount = e.posts('/api/teleop/follow').length;
  e.doc.focused = false;
  e.win.emit('blur');
  await flush();
  const afterBlur = e.posts('/api/teleop/follow');
  assert.equal(afterBlur.length, followCount + 1, '失焦必须自动关闭跟随');
  assert.equal(afterBlur[afterBlur.length - 1].body.enabled, false);
  assert.equal(e.el('teleopFollowToggle').checked, false);
  e.doc.focused = true;
  e.win.emit('focus');
  await flush();
  tests.push('follow gate: blocked until ready, enabled when ready, auto-cancelled on emergency and on blur');

  // ---- 8. 离线 3D 轨迹预览：只读 GET，绝不触发 /api/play ----
  await e.click('resetEstopBtn');
  const playBefore = e.posts('/api/play').length;
  assert(e.el('previewRecordingBtn').disabled, '未选择动作时不得允许预览');
  e.el('recordingSelect').value = 'b'.repeat(32);
  await e.el('recordingSelect').emit('change');
  await flush();
  assert.equal(e.el('previewRecordingBtn').disabled, false);
  await e.click('previewRecordingBtn');
  assert.equal(e.gets('/api/recordings/' + 'b'.repeat(32)).length, 1);
  const previewCall = e.lastViewer('playPreviewFrames');
  assert(previewCall, 'playPreviewFrames not called');
  assert.equal(previewCall.frames.length, 3);
  assert.equal(e.posts('/api/play').length, playBefore, '离线预览不得触发真机回放');
  assert(e.el('previewStatus').textContent.includes('不写串口'));

  const ghostCallsDuringPreview = e.viewerCalls.filter(c => c.name === 'setGhostPose').length;
  await e.poll();
  assert.equal(
    e.viewerCalls.filter(c => c.name === 'setGhostPose').length,
    ghostCallsDuringPreview,
    '离线预览期间 500ms 状态轮询不得调用 setGhostPose 覆盖虚影'
  );

  e.previewHandle.onProgress(2, 3);
  assert(e.el('previewStatus').textContent.includes('2 / 3'));
  e.previewHandle.onDone();
  await flush();
  assert(e.el('previewStatus').textContent.includes('离线预览结束'));
  assert(e.el('stopPreviewBtn').disabled);
  assert(
    e.viewerCalls.filter(c => c.name === 'setGhostPose').length > ghostCallsDuringPreview,
    '离线预览结束后应恢复 setGhostPose 同步'
  );

  await e.click('previewRecordingBtn');
  assert(e.lastViewer('playPreviewFrames'));
  await e.click('stopPreviewBtn');
  assert(e.lastViewer('stopPreview'), 'stopPreview not called');
  assert.equal(e.posts('/api/play').length, playBefore, '停止预览同样不得触发真机回放');
  tests.push('offline 3D trajectory preview fetches frames on click and never posts /api/play');

  // ---- 9. 静态红线：零外网、零渐变、零 Emoji、零内联脚本与样式 ----
  const html = fs.readFileSync(root + '/static/index.html', 'utf8');
  const css = fs.readFileSync(root + '/static/style.css', 'utf8');
  const app = fs.readFileSync(root + '/static/app.js', 'utf8');
  const viewerSource = fs.readFileSync(root + '/static/so101_viewer.js', 'utf8');
  const emoji = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u;
  for (const [name, source] of [['index.html', html], ['style.css', css], ['app.js', app], ['so101_viewer.js', viewerSource]]) {
    assert(!emoji.test(source), name + ' contains emoji');
    assert(!/https?:\/\//.test(source), name + ' contains an external URL');
  }
  assert(!/linear-gradient|radial-gradient/.test(css), 'style.css must stay gradient free');
  assert(!/<style/i.test(html), 'index.html must not ship inline style');
  for (const tag of html.match(/<script[^>]*>/g) || []) assert(/src=/.test(tag), 'inline script is not allowed: ' + tag);
  assert(viewerSource.includes('./vendor/three.module.js'));
  assert(viewerSource.includes('./vendor/OrbitControls.js'));
  assert(/^\s*"use strict"/.test(app));

  // 桌面单屏零滚动：>=1024px 固定 100vh，右侧四个标签面板齐全。
  const desktopBlock = css.slice(css.indexOf('@media (min-width: 1024px)'));
  assert(desktopBlock.length > 0, 'style.css missing desktop >=1024 fixed layout block');
  assert(/overflow:\s*hidden/.test(desktopBlock), 'desktop layout must hide page overflow');
  assert(/height:\s*calc\(100vh - 48px\)/.test(desktopBlock), 'shell must fit inside 100vh minus topbar');
  for (const id of ['panelSerial', 'panelControl', 'panelRecord', 'panelLog']) {
    assert(html.includes('id="' + id + '"'), 'missing tab panel ' + id);
  }
  // 并排默认双臂：待机也要有主臂，只有叠合或显示源=12V 从臂才回单臂。
  assert(viewerSource.includes('STANDBY_LEADER_RAW'), 'viewer must keep a distinct leader standby pose');
  assert(
    /sideBySideActive = state\.layoutMode === "side_by_side" && effectiveSource === "auto"/.test(viewerSource),
    'side-by-side must remain dual before any serial connection'
  );
  tests.push('static audit: no external URL, no gradient, no emoji, no inline script or style, local vendor imports only');

  assert(e.calls.filter(x => x.init.method === 'POST').every(x => x.init.headers['X-SO101-Token'] === 'test-csrf-token' && x.body.client_id === 'fixture-client'));
  tests.push('all mutations carry the CSRF token and per-tab owner');

  const report = {environment:'Node.js VM + minimal DOM/API fixture; not a real browser, WebGL surface or serial bus', passed:tests, count:tests.length};
  console.log(JSON.stringify(report, null, 2));
})().catch(error => { console.error(error); process.exitCode = 1; });
