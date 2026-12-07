// 前端行为测试：3D 数字孪生接口、双摄 POV 切镜、工位布局本机记忆、射线拾取联动、
// UVC 双摄抽屉、串口列表降噪、滑块与虚影联动、预设点位、7.4V 主臂只读挂载、
// 安全跟随门禁、离线 3D 轨迹预览与多动作工单。
// 环境：Node.js VM + 轻量 DOM/API 夹具；不是真实浏览器渲染，也不是真机或串口测试。
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const root = require('node:path').resolve(__dirname, '../release_win11');
const tests = [];
const clone = x => structuredClone(x);
const plain = x => JSON.parse(JSON.stringify(x));
const flush = async () => { for (let n = 0; n < 12; n++) await new Promise(setImmediate); };
const LAYOUT_KEY = 'so101_win11_workcell_layout_v1';
const CAMERA_STORAGE_KEY = 'so101_win11_cameras_v1';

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
// 轻量解析：识别开始/结束标签、属性与标签后的纯文本，并按真实父子关系嵌套，
// 便于断言卡片标题行、静态下拉选项等结构；所有节点仍登记在 doc.nodes 供 getElementById 使用。
const VOID_TAGS = new Set(['meta', 'link', 'input', 'img', 'br', 'hr', 'source', 'track', 'wbr']);
function parse(doc, html, parent) {
  const tokens = /<(\/?)([a-z][\w-]*)\b([^>]*)>/g;
  const stack = [];
  let match;
  while ((match = tokens.exec(html))) {
    const name = match[2];
    if (match[1] === '/') {
      for (let index = stack.length - 1; index >= 0; index -= 1) {
        if (stack[index].tagName === name) { stack.length = index; break; }
      }
      continue;
    }
    const attrs = {};
    for (const attr of match[3].matchAll(/([\w-]+)(?:="([^"]*)")?/g)) attrs[attr[1]] = attr[2] === undefined ? true : attr[2];
    const node = new Element(doc, name, attrs);
    const text = html.slice(match.index + match[0].length).split('<')[0].trim();
    if (text) node.textContent = text;
    const top = stack.length ? stack[stack.length - 1] : parent;
    if (top) top.append(node);
    if (!/\/>$/.test(match[0]) && !VOID_TAGS.has(name)) stack.push(node);
  }
}

function makeStorage() {
  const map = new Map();
  return {
    getItem(key) { return map.has(key) ? map.get(key) : null; },
    setItem(key, value) { map.set(key, String(value)); },
    removeItem(key) { map.delete(key); },
  };
}

const DEFAULT_PORTS = [
  {device: 'COM17', description: 'USB Serial Device (VID:PID=1A86:7523)', usb_description: 'USB Serial Device', preferred: true},
  {device: 'COM18', description: 'leader fixture'},
  {device: '/dev/ttyS0', description: 'legacy serial', legacy: true},
  {device: '/dev/ttyS1', description: 'legacy serial', legacy: true},
];

function environment(options = {}) {
  const storage = options.storage || makeStorage();
  const mediaCalls = [];
  const mediaRequests = [];
  const canvasOps = [];
  const downloads = [];
  const navigatorMock = options.media === false ? undefined : {
    mediaDevices: {
      async enumerateDevices() {
        mediaCalls.push('enumerateDevices');
        mediaRequests.push({method: 'enumerateDevices'});
        return options.devices || [];
      },
      async getUserMedia(constraints) {
        mediaCalls.push('getUserMedia');
        mediaRequests.push({method: 'getUserMedia', constraints: constraints ? clone(constraints) : constraints});
        if (typeof options.getUserMedia === 'function') {
          return await options.getUserMedia(constraints);
        }
        const error = new Error('Requested device not found');
        error.name = 'NotFoundError';
        throw error;
      },
    },
  };

  const doc = {
    nodes: [], listeners: {}, hidden: false, focused: true,
    get body() { return options.mockCanvas ? (this.nodes.find(x => x.tagName === 'body') || null) : undefined; },
    createElement(tag) {
      const node = new Element(this, tag);
      if (options.mockCanvas) {
        if (tag === 'canvas') {
          node.width = 0;
          node.height = 0;
          node.getContext = (type) => {
            canvasOps.push({op: 'getContext', type});
            if (type !== '2d') return null;
            return {
              save() { canvasOps.push({op: 'save'}); },
              translate(x, y) { canvasOps.push({op: 'translate', x, y}); },
              scale(x, y) { canvasOps.push({op: 'scale', x, y}); },
              drawImage(source, dx, dy, dw, dh) {
                canvasOps.push({op: 'drawImage', sourceId: source && source.id ? source.id : '', dx, dy, dw, dh});
              },
              restore() { canvasOps.push({op: 'restore'}); },
            };
          };
          node.toDataURL = (mime) => {
            canvasOps.push({op: 'toDataURL', mime, width: node.width, height: node.height});
            return 'data:image/png;base64,SO101FAKEPNG';
          };
        } else if (tag === 'a') {
          node.click = () => { downloads.push({href: node.href, download: node.download}); };
        } else if (tag === 'video') {
          node.videoWidth = 1280;
          node.videoHeight = 720;
          node.play = () => { node.played = true; return Promise.resolve(); };
        }
      }
      return node;
    },
    createTextNode(text) { const el = new Element(this, '#text'); el.textContent = text; return el; },
    getElementById(id) { return this.nodes.find(x => x.id === id) || null; },
    querySelectorAll(selector) { assert.equal(selector, '.jog'); return this.nodes.filter(x => x.className.split(' ').includes('jog')); },
    hasFocus() { return this.focused; },
    addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); },
    emit(type, event = {}) { for (const f of this.listeners[type] || []) f(event); },
  };

  const viewerCalls = [];
  let previewHandle = null;
  let viewerCallbacks = null;
  const viewerApi = {
      setLivePose(raw, limits, label) { viewerCalls.push({name: 'setLivePose', raw, limits, label}); },
      setGhostPose(raw, limits, visible, label) { viewerCalls.push({name: 'setGhostPose', raw, limits, visible, label}); },
      setLeaderPose(raw, limits, visible) { viewerCalls.push({name: 'setLeaderPose', raw, limits, visible}); },
      setSourceMode(mode) { viewerCalls.push({name: 'setSourceMode', mode}); },
      setLayoutMode(mode) { viewerCalls.push({name: 'setLayoutMode', mode}); },
      setCameraView(view) { viewerCalls.push({name: 'setCameraView', view}); },
      setOverheadCameraVisible(visible) { viewerCalls.push({name: 'setOverheadCameraVisible', visible}); },
      setWristCameraVisible(visible) { viewerCalls.push({name: 'setWristCameraVisible', visible}); },
      setWristFrustumVisible(visible) { viewerCalls.push({name: 'setWristFrustumVisible', visible}); },
      setSceneLayout(layout) { viewerCalls.push({name: 'setSceneLayout', layout: plain(layout)}); },
      getSceneLayout() { const last = viewerCalls.filter(c => c.name === 'setSceneLayout').pop(); return last ? last.layout : null; },
      resetSceneLayout() { viewerCalls.push({name: 'resetSceneLayout'}); },
      setPropsLocked(locked) { viewerCalls.push({name: 'setPropsLocked', locked}); },
      selectProp(propId) { viewerCalls.push({name: 'selectProp', propId}); },
      setTrailVisible(visible) { viewerCalls.push({name: 'setTrailVisible', visible}); },
      clearTcpTrail() { viewerCalls.push({name: 'clearTcpTrail'}); },
      setHighlightedJoint(index) { viewerCalls.push({name: 'setHighlightedJoint', index}); },
      setCallbacks(callbacks) {
        viewerCalls.push({name: 'setCallbacks', keys: Object.keys(callbacks || {})});
        viewerCallbacks = callbacks || {};
      },
      playPreviewFrames(frames, limits, onProgress, onDone) {
        viewerCalls.push({name: 'playPreviewFrames', frames, limits});
        previewHandle = {onProgress, onDone};
        return true;
      },
      stopPreview() { viewerCalls.push({name: 'stopPreview'}); return true; },
      getDebugState() { return {ready: true, webgl: true, meshesLoaded: 16, meshesTotal: 16, framesRendered: 0, liveRaw: null, ghostRaw: null, tcpMm: null, layoutMode: 'side_by_side', sideBySideActive: false}; },
    };
  const win = {
    listeners: {},
    addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); },
    emit(type, event = {}) { for (const f of this.listeners[type] || []) f(event); },
    SO101Viewer: options.delayViewer ? undefined : viewerApi,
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
    recording:{active:false, samples:0, follow:false}, playback:{active:false, paused:false, index:0, total:0},
    settings:{max_velocity_deg_s:15, max_acceleration_deg_s2:30, soft_start_s:3,
      follow_deadband_raw:0, follow_smoothing:0},
    product:{active:false, summary:null, actions:[], loops:1, segments:0, remaining:0, max_tracking_error_deg:0},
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
  const portFixture = options.ports || DEFAULT_PORTS;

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
        payload = {ok:true, ports: clone(portFixture)};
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
      } else if (url === '/api/teleop/config') {
        assert.equal(typeof body.deadband_raw, 'number');
        assert.equal(typeof body.smoothing, 'number');
        data.settings.follow_deadband_raw = body.deadband_raw;
        data.settings.follow_smoothing = body.smoothing;
        result = {deadband_raw: body.deadband_raw, smoothing: body.smoothing};
      } else if (url === '/api/teleop/record') {
        assert(data.teleop.follow_enabled);
        data.recording = {active:true, name:body.name, samples:3, follow:true};
        result = {recording_id:'d'.repeat(32), name:body.name, samples:3};
      } else if (url === '/api/product/run') {
        assert(data.armed);
        assert(Array.isArray(body.actions) && body.actions.length);
        assert(body.loops >= 1);
        data.product = {active:true, summary:null, actions:body.actions, loops:body.loops,
          segments:body.actions.length * body.loops, remaining:1, max_tracking_error_deg:0.4};
        data.playback = {active:true, paused:false, index:0, total:body.actions.length, kind:'product'};
        data.busy = true;
        result = {segments: body.actions.length * body.loops};
      } else if (url === '/api/recordings/rename') {
        const record = recordings.find(r => r.id === body.recording_id);
        assert(record, 'rename target missing');
        record.name = body.name;
        result = {recording_id: body.recording_id, name: body.name};
      } else if (url === '/api/recordings/delete') {
        const index = recordings.findIndex(r => r.id === body.recording_id);
        assert(index >= 0, 'delete target missing');
        recordings.splice(index, 1);
        result = {deleted: body.recording_id};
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
    sessionStorage:{getItem:() => null, setItem:() => {}}, localStorage: storage, AbortController,
    Option:function(text, value){ const el = new Element(null, 'option'); el.textContent = text; el.value = value; return el; },
    Date, Math, Number, String, JSON, Promise, Error, RegExp, setTimeout, clearTimeout,
    setInterval:(fn, period) => { intervals[period] = fn; return period; }, clearInterval:() => {}};
  if (navigatorMock) ctx.navigator = navigatorMock;

  vm.runInNewContext(fs.readFileSync(root + '/static/app.js', 'utf8'), ctx, {filename:'release_win11/static/app.js'});

  const el = id => { const node = doc.getElementById(id); assert(node, 'Missing DOM id ' + id); return node; };
  const posts = url => calls.filter(x => x.url === url && x.init.method === 'POST');
  const gets = url => calls.filter(x => x.url === url && x.init.method === 'GET');
  const lastViewer = name => { const list = viewerCalls.filter(c => c.name === name); return list.length ? list[list.length - 1] : null; };

  return {doc, win, data, calls, intervals, el, viewerCalls, posts, gets, lastViewer, storage, mediaCalls,
    mediaRequests, canvasOps, downloads,
    attachViewer() { win.SO101Viewer = viewerApi; },
    get previewHandle() { return previewHandle; },
    get viewerCallbacks() { return viewerCallbacks; },
    async click(id) { assert(!el(id).disabled, id + ' disabled'); await el(id).emit('click'); await flush(); },
    async change(id, value) { if (value !== undefined) el(id).value = String(value); await el(id).emit('change'); await flush(); },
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
  const storage = makeStorage();
  const e = environment({storage});
  await flush();

  // ---- 1. 启动阶段：只读三支 GET，零 POST，视口回调与布局必定注册 ----
  assert.equal(e.calls.filter(x => x.init.method === 'POST').length, 0);
  const startupGets = e.calls.map(x => x.url).sort();
  assert.deepEqual(startupGets, ['/api/ports', '/api/recordings', '/api/status']);
  assert.equal(e.doc.querySelectorAll('.jog').length, 12);
  assert(e.el('teleopFollowToggle').disabled);
  assert.equal(e.el('teleopFollowToggle').checked, false);
  assert(e.el('leaderBadge').textContent.includes('主臂未挂载'));
  assert(e.lastViewer('setLivePose').raw === null);
  assert(e.lastViewer('setLeaderPose').raw === null);
  assert.equal(e.lastViewer('setLayoutMode').mode, 'side_by_side');
  assert(e.el('layoutSideBySideBtn').className.includes('active-view'));
  assert(!e.el('layoutOverlayBtn').className.includes('active-view'));
  assert.equal(e.el('layoutModeLabel').textContent, '并排（左 7.4V 主臂 / 右 12V 从臂）');
  assert(!e.viewerCalls.some(c => c.name === 'playPreviewFrames'));
  // 回调与初始布局必须注册成功（so101_viewer.js 早于或晚于 defer 脚本都成立）
  const callbacks = e.viewerCallbacks;
  assert(callbacks, 'setCallbacks 未被调用');
  for (const key of ['onJointHover', 'onJointSelect', 'onLayoutChange', 'onPropSelect']) {
    assert.equal(typeof callbacks[key], 'function', '缺少回调 ' + key);
  }
  const initialLayout = e.lastViewer('setSceneLayout');
  assert(initialLayout, '启动时未下发 setSceneLayout');
  assert.equal(initialLayout.layout.overhead.xMm, 340);
  assert.equal(initialLayout.layout.overhead.yMm, 70);
  assert.equal(initialLayout.layout.overhead.heightMm, 550);
  assert.equal(initialLayout.layout.overhead.yawDeg, -24);
  assert.equal(initialLayout.layout.overhead.pitchDeg, -70);
  assert.equal(initialLayout.layout.matA.xMm, 105);
  assert.equal(initialLayout.layout.matB.xMm, 295);
  assert.equal(e.mediaCalls.length, 0, '启动阶段不得调用任何摄像头接口');
  tests.push('startup: only status/ports/recordings GET, zero POST, viewer callbacks and default layout registered, camera API untouched');

  // ---- 2. 底部六轴卡片：短标题、卡片 id 与结构 ----
  const expectedTitles = ['底座', '肩部', '肘部', '腕俯仰', '腕旋转', '夹爪'];
  const cardTitles = [0,1,2,3,4,5].map(index => {
    const card = e.el('joint-card-' + index);
    assert.equal(card.className.includes('joint-card'), true, 'joint-card-' + index + ' 缺少 joint-card 类');
    const title = card.children.find(node => node.className.split(' ').includes('joint-title'));
    assert(title, 'joint-card-' + index + ' 缺少 joint-title');
    const heading = title.children.find(node => node.tagName === 'h3');
    assert(heading, 'joint-card-' + index + ' 缺少 h3 标题');
    const meta = e.el('joint-meta-' + index);
    assert(title.children.includes(meta), 'joint-meta-' + index + ' 必须在标题行内');
    return heading.textContent;
  });
  assert.deepEqual(cardTitles, expectedTitles);
  const targetLabels = e.el('targetInputs').children.map(node => node.textContent);
  assert.deepEqual(targetLabels, expectedTitles);
  const sliderLabels = [...fs.readFileSync(root + '/static/index.html', 'utf8')
    .matchAll(/<label class="slider-field"><span>([^<]+)<\/span><input id="slider-(\d)"/g)]
    .sort((a, b) => Number(a[2]) - Number(b[2])).map(match => match[1]);
  assert.deepEqual(sliderLabels, expectedTitles);
  tests.push('six axis cards use the fixed short titles and keep id/meta structure for readback and jog');

  // ---- 3. 双摄第一视角切镜 + 滑块与虚影联动（零网络请求） ----
  const beforeView = e.calls.length;
  await e.click('viewOverheadPovBtn');
  assert.equal(e.lastViewer('setCameraView').view, 'overhead_pov');
  assert(e.el('viewOverheadPovBtn').className.includes('active-view'));
  assert(!e.el('viewIsoBtn').className.includes('active-view'));
  assert.equal(e.el('cameraModeLabel').textContent, '顶视 200W POV');
  await e.click('viewWristPovBtn');
  assert.equal(e.lastViewer('setCameraView').view, 'wrist_pov');
  assert(e.el('viewWristPovBtn').className.includes('active-view'));
  assert.equal(e.el('cameraModeLabel').textContent, '腕部 100W POV');
  await e.click('viewIsoBtn');
  assert.equal(e.lastViewer('setCameraView').view, 'iso');
  assert.equal(e.el('cameraModeLabel').textContent, '自由视角');
  assert.equal(e.calls.length, beforeView, '视角切换不得产生任何网络请求');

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

  assert.equal(e.calls.length, beforeView, '滑块、虚影、视角与显示源切换不得产生任何请求');
  assert.equal(e.posts('/api/target').length, 0);
  assert.equal(e.posts('/api/jog').length, 0);
  tests.push('dual camera POV switches call setCameraView with zero requests; sliders and targets only drive the 3D ghost');

  // ---- 4. 工位布局：微调、锁定、道具选择、腕部相机、尾迹与本机记忆（零网络请求） ----
  const beforeScene = e.calls.length;
  await e.change('overheadXInput', '300');
  assert.equal(e.lastViewer('setSceneLayout').layout.overhead.xMm, 300);
  await e.change('overheadYInput', '120');
  await e.change('overheadHeightInput', '620');
  await e.change('overheadYawInput', '35');
  await e.change('overheadPitchInput', '-45');
  assert.equal(e.lastViewer('setSceneLayout').layout.overhead.heightMm, 620);
  assert.equal(e.lastViewer('setSceneLayout').layout.overhead.yawDeg, 35);
  assert.equal(e.lastViewer('setSceneLayout').layout.overhead.pitchDeg, -45);
  // 超出范围按允许范围收敛，不静默丢弃（顶视 X: ±355，标定垫 A/B X: ±335、Y: 55..545）
  await e.change('overheadXInput', '999');
  assert.equal(e.el('overheadXInput').value, '355');
  assert.equal(e.lastViewer('setSceneLayout').layout.overhead.xMm, 355);
  await e.change('matAXInput', '999');
  assert.equal(e.el('matAXInput').value, '335');
  assert.equal(e.lastViewer('setSceneLayout').layout.matA.xMm, 335);
  await e.change('matAYInput', '10');
  assert.equal(e.el('matAYInput').value, '55');
  assert.equal(e.lastViewer('setSceneLayout').layout.matA.yMm, 55);
  await e.change('matBXInput', '-999');
  assert.equal(e.el('matBXInput').value, '-335');
  assert.equal(e.lastViewer('setSceneLayout').layout.matB.xMm, -335);
  await e.change('matBYInput', '999');
  assert.equal(e.el('matBYInput').value, '545');
  assert.equal(e.lastViewer('setSceneLayout').layout.matB.yMm, 545);

  await e.change('matAXInput', '90');
  await e.change('matAYInput', '330');
  await e.change('matAYawInput', '15');
  await e.change('matBXInput', '280');
  await e.change('matBYInput', '360');
  await e.change('matBYawInput', '-10');
  const matLayout = e.lastViewer('setSceneLayout').layout;
  assert.equal(matLayout.matA.xMm, 90);
  assert.equal(matLayout.matA.yawDeg, 15);
  assert.equal(matLayout.matB.xMm, 280);
  assert.equal(matLayout.matB.yawDeg, -10);

  assert.equal(e.el('overheadFrustumToggle').checked, false);
  e.el('overheadFrustumToggle').checked = true;
  await e.el('overheadFrustumToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setSceneLayout').layout.overhead.frustum, true);
  e.el('overheadFrustumToggle').checked = false;
  await e.el('overheadFrustumToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setSceneLayout').layout.overhead.frustum, false);

  e.el('propsLockToggle').checked = true;
  await e.el('propsLockToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setPropsLocked').locked, true);
  assert(e.el('layoutLockHint').textContent.includes('已锁定'));

  await e.click('selectPropOverheadBtn');
  assert.equal(e.lastViewer('selectProp').propId, 'overhead');
  assert(e.el('selectPropOverheadBtn').className.includes('active-view'));
  await e.click('selectPropMatBBtn');
  assert.equal(e.lastViewer('selectProp').propId, 'matB');
  assert(!e.el('selectPropOverheadBtn').className.includes('active-view'));
  e.viewerCallbacks.onPropSelect('matA');
  await flush();
  assert(e.el('selectPropMatABtn').className.includes('active-view'));

  e.el('wristCamToggle').checked = false;
  await e.el('wristCamToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setWristCameraVisible').visible, false);
  assert.equal(e.el('wristFrustumToggle').checked, false);
  e.el('wristFrustumToggle').checked = true;
  await e.el('wristFrustumToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setWristFrustumVisible').visible, true);
  e.el('wristFrustumToggle').checked = false;
  await e.el('wristFrustumToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setWristFrustumVisible').visible, false);
  await e.change('wristOffsetAxialInput', '12');
  await e.change('wristOffsetRadialInput', '-8');
  await e.change('wristPitchInput', '20');
  const wristLayout = e.lastViewer('setSceneLayout').layout.wrist;
  assert.equal(wristLayout.offsetAxialMm, 12);
  assert.equal(wristLayout.offsetRadialMm, -8);
  assert.equal(wristLayout.pitchDeg, 20);

  e.el('trailToggle').checked = false;
  await e.el('trailToggle').emit('change');
  await flush();
  assert.equal(e.lastViewer('setTrailVisible').visible, false);
  await e.click('clearTrailBtn');
  assert(e.viewerCalls.some(c => c.name === 'clearTcpTrail'));

  const stored = JSON.parse(e.storage.getItem(LAYOUT_KEY) || 'null');
  assert(stored, '布局必须写入 localStorage');
  assert.equal(stored.overhead.xMm, 355);
  assert.equal(stored.matB.yawDeg, -10);
  assert.equal(stored.wrist.offsetAxialMm, 12);
  assert.equal(stored.locked, true);
  assert.equal(stored.trail, false);
  assert(e.el('layoutPersistStatus').textContent.includes('已记忆'));
  assert.equal(e.calls.length, beforeScene, '工位布局、锁定、道具与尾迹操作不得产生任何网络请求');
  assert.equal(e.posts('/api/jog').length, 0);

  // 3D 拖拽回调：实时同步输入与本机记忆，局部更新保留其他字段，且不回推布局、不发请求
  const pushesBeforeDrag = e.viewerCalls.filter(c => c.name === 'setSceneLayout').length;
  e.viewerCallbacks.onLayoutChange({overhead: {xMm: 120, yMm: 90, heightMm: 500}, matA: {xMm: 80, yMm: 300, yawDeg: 5}});
  await flush();
  assert.equal(e.el('overheadXInput').value, '120');
  assert.equal(e.el('overheadYInput').value, '90');
  assert.equal(e.el('overheadYawInput').value, '35', '局部布局回调不得抹掉未传入的顶视偏航角');
  assert.equal(e.el('matAXInput').value, '80');
  assert.equal(e.el('matBXInput').value, '280', '局部布局回调不得抹掉未传入的工位 B 坐标');
  assert.equal(e.el('wristOffsetAxialInput').value, '12', '局部布局回调不得抹掉未传入的腕部偏置');
  assert.equal(JSON.parse(e.storage.getItem(LAYOUT_KEY)).overhead.xMm, 120);
  assert.equal(JSON.parse(e.storage.getItem(LAYOUT_KEY)).matB.yawDeg, -10);
  assert.equal(e.viewerCalls.filter(c => c.name === 'setSceneLayout').length, pushesBeforeDrag, '拖拽回调不得回推布局');
  assert.equal(e.calls.length, beforeScene);

  // 重启恢复：同一份本机存储必须被读回并下发给 3D 视口
  const restarted = environment({storage});
  await flush();
  const restored = restarted.lastViewer('setSceneLayout');
  assert(restored, '重启后未下发 setSceneLayout');
  assert.equal(restored.layout.overhead.xMm, 120);
  assert.equal(restored.layout.matA.xMm, 80);
  assert.equal(restarted.el('overheadXInput').value, '120');
  assert.equal(restarted.el('propsLockToggle').checked, true);
  assert.equal(restarted.el('trailToggle').checked, false);
  assert(restarted.el('layoutPersistStatus').textContent.includes('已恢复'));

  // 延迟加载 3D 模块时，syncViewer 仍能惰性补绑回调与布局
  const lateViewerEnv = environment({storage, delayViewer: true});
  await flush();
  assert.equal(lateViewerEnv.viewerCallbacks, null);
  lateViewerEnv.attachViewer();
  await lateViewerEnv.poll();
  assert(lateViewerEnv.viewerCallbacks, '延迟挂载 SO101Viewer 后 syncViewer 必须补注册回调');
  assert.equal(lateViewerEnv.lastViewer('setSceneLayout').layout.overhead.xMm, 120);

  // 一键重置默认工位（同步清空道具选中态）
  assert(e.el('selectPropMatABtn').className.includes('active-view'));
  await e.click('resetLayoutBtn');
  assert(e.viewerCalls.some(c => c.name === 'resetSceneLayout'));
  const afterReset = e.lastViewer('setSceneLayout').layout;
  assert.equal(afterReset.overhead.xMm, 340);
  assert.equal(afterReset.overhead.yMm, 70);
  assert.equal(afterReset.matA.xMm, 105);
  assert.equal(afterReset.matB.xMm, 295);
  assert.equal(afterReset.wrist.offsetAxialMm, 0);
  assert.equal(e.el('overheadXInput').value, '340');
  assert.equal(e.el('propsLockToggle').checked, false);
  assert.equal(e.el('trailToggle').checked, true);
  assert(!e.el('selectPropOverheadBtn').className.includes('active-view'), '重置布局后必须清除顶视支架选中态');
  assert(!e.el('selectPropMatABtn').className.includes('active-view'), '重置布局后必须清除工位 A 选中态');
  assert(!e.el('selectPropMatBBtn').className.includes('active-view'), '重置布局后必须清除工位 B 选中态');
  const afterResetStored = JSON.parse(e.storage.getItem(LAYOUT_KEY));
  assert.equal(afterResetStored.overhead.xMm, 340);
  assert.equal(afterResetStored.locked, false);
  assert.equal(e.calls.length, beforeScene, '重置默认工位不得产生任何网络请求');
  tests.push('workcell layout: overhead stand, A/B mats, wrist camera, trail, lock, prop select, 3D drag sync, localStorage memory, restart restore and reset all stay offline');

  // ---- 4b. 字段别名双向兼容：读回 showFrustum / trailEnabled 优先，下发时两个名字同值 ----
  e.viewerCallbacks.onLayoutChange({overhead: {showFrustum: false}, wrist: {showFrustum: false}, trailEnabled: false});
  await flush();
  assert.equal(e.el('overheadFrustumToggle').checked, false);
  assert.equal(e.el('wristFrustumToggle').checked, false);
  assert.equal(e.el('trailToggle').checked, false);
  await e.change('overheadYInput', '80');
  const aliasPayload = e.lastViewer('setSceneLayout').layout;
  assert.equal(aliasPayload.overhead.showFrustum, false);
  assert.equal(aliasPayload.overhead.frustum, false);
  assert.equal(aliasPayload.wrist.showFrustum, false);
  assert.equal(aliasPayload.wrist.frustum, false);
  assert.equal(aliasPayload.trailEnabled, false);
  assert.equal(aliasPayload.trail, false);
  assert.equal(e.calls.length, beforeScene, '别名兼容路径同样不得产生任何网络请求');

  const aliasStorage = makeStorage();
  aliasStorage.setItem(LAYOUT_KEY, JSON.stringify({
    overhead: {xMm: 111, showFrustum: false}, wrist: {showFrustum: false}, trailEnabled: false, locked: true,
  }));
  const aliasEnv = environment({storage: aliasStorage});
  await flush();
  assert.equal(aliasEnv.el('overheadXInput').value, '111');
  assert.equal(aliasEnv.el('overheadFrustumToggle').checked, false);
  assert.equal(aliasEnv.el('wristFrustumToggle').checked, false);
  assert.equal(aliasEnv.el('trailToggle').checked, false);
  assert.equal(aliasEnv.el('propsLockToggle').checked, true);
  tests.push('layout field aliases: showFrustum/trailEnabled are accepted on readback and both names are emitted with identical values');

  // ---- 5. 射线拾取双向联动 ----
  const beforePick = e.calls.length;
  e.viewerCallbacks.onJointHover(2);
  await flush();
  assert(e.el('joint-card-2').className.includes('is-hovered'));
  e.viewerCallbacks.onJointHover(3);
  await flush();
  assert(!e.el('joint-card-2').className.includes('is-hovered'));
  assert(e.el('joint-card-3').className.includes('is-hovered'));
  e.viewerCallbacks.onJointHover(null);
  await flush();
  assert(!e.el('joint-card-3').className.includes('is-hovered'));

  e.viewerCallbacks.onJointSelect(4);
  await flush();
  assert(e.el('joint-card-4').className.includes('is-selected'));
  e.viewerCallbacks.onJointSelect(1);
  await flush();
  assert(!e.el('joint-card-4').className.includes('is-selected'));
  assert(e.el('joint-card-1').className.includes('is-selected'));
  e.viewerCallbacks.onJointSelect(null);
  await flush();
  assert(!e.el('joint-card-1').className.includes('is-selected'));

  const hoveredCard = e.el('joint-card-5');
  await hoveredCard.emit('mouseenter');
  await flush();
  assert.equal(e.lastViewer('setHighlightedJoint').index, 5);
  await hoveredCard.emit('mouseleave');
  await flush();
  assert.equal(e.lastViewer('setHighlightedJoint').index, null);
  assert.equal(e.calls.length, beforePick, '射线拾取联动不得产生任何网络请求');
  tests.push('raycast pick: 3D hover/select highlights the matching axis card and card hover highlights the 3D joint, with zero requests');

  // ---- 6. UVC 双摄抽屉：默认折叠、仅点击后调用、无设备时温和提示 ----
  const htmlSource = fs.readFileSync(root + '/static/index.html', 'utf8');
  const drawerTag = (htmlSource.match(/<details id="uvcDrawer"[^>]*>/) || [])[0];
  assert(drawerTag, 'index.html 缺少 uvcDrawer');
  assert(!/\sopen\b/.test(drawerTag), 'UVC 抽屉必须默认折叠');
  const beforeUvc = e.calls.length;
  assert.equal(e.mediaCalls.length, 0, '展开前不得调用摄像头接口');
  await e.click('uvcTopStartBtn');
  assert(e.mediaCalls.includes('getUserMedia'), '点击开启后才允许调用 getUserMedia');
  assert(e.el('uvcTopPlaceholder').textContent.includes('无法打开'));
  assert(e.el('uvcStatus').textContent.includes('未开启'));
  assert(e.el('uvcTopStopBtn').disabled);
  assert(!e.el('uvcTopStartBtn').disabled);
  await e.click('uvcWristStartBtn');
  assert(e.el('uvcWristPlaceholder').textContent.includes('无法打开'));
  await e.click('uvcRefreshBtn');
  assert(e.mediaCalls.includes('enumerateDevices'));
  assert(e.el('uvcStatus').textContent.includes('未枚举'));
  e.el('uvcMirrorToggle').checked = false;
  await e.el('uvcMirrorToggle').emit('change');
  await flush();
  assert.equal(e.calls.length, beforeUvc, 'UVC 抽屉不得产生任何后端请求或串口写入');
  assert.equal(e.posts('/api/camera/config').length, 0);

  const noMedia = environment({media: false});
  await flush();
  await noMedia.click('uvcWristStartBtn');
  assert(noMedia.el('uvcWristPlaceholder').textContent.includes('未提供摄像头接口'));
  assert.equal(noMedia.mediaCalls.length, 0);
  tests.push('UVC drawer stays collapsed, never touches the camera API before a click, and degrades quietly without devices or API');

  // ---- 7. 串口列表降噪：传统串口默认折叠，勾选后追加 ----
  assert.deepEqual(e.el('portSelect').options.map(o => o.value), ['auto', 'COM17', 'COM18']);
  assert.deepEqual(e.el('leaderPortSelect').options.map(o => o.value), ['', 'COM17', 'COM18']);
  assert.equal(e.el('legacyPortsWrap').hidden, false);
  assert(e.el('portDetail').textContent.includes('已枚举 2 个活动串口（已折叠 2 个传统串口）'));
  assert(e.el('portSelect').options[1].textContent.includes('USB Serial Device'));
  assert(!e.el('portSelect').options[1].textContent.includes('VID:PID'), 'preferred 端口应展示简洁 USB 描述');
  const beforePorts = e.calls.length;
  e.el('showLegacyPortsToggle').checked = true;
  await e.el('showLegacyPortsToggle').emit('change');
  await flush();
  assert.deepEqual(e.el('portSelect').options.map(o => o.value), ['auto', 'COM17', 'COM18', '/dev/ttyS0', '/dev/ttyS1']);
  assert(e.el('portDetail').textContent.includes('已枚举 2 个活动串口（已展开显示 2 个传统串口）'));
  assert.equal(e.calls.length, beforePorts, '折叠开关不得重新枚举串口');
  e.el('showLegacyPortsToggle').checked = false;
  await e.el('showLegacyPortsToggle').emit('change');
  await flush();
  assert.deepEqual(e.el('portSelect').options.map(o => o.value), ['auto', 'COM17', 'COM18']);
  assert(e.el('portDetail').textContent.includes('已枚举 2 个活动串口（已折叠 2 个传统串口）'));

  const windowsLike = environment({ports: [{device: 'COM17', description: 'USB Serial Device', preferred: true}]});
  await flush();
  assert.equal(windowsLike.el('legacyPortsWrap').hidden, true, '无传统串口时折叠控件必须保持隐藏');
  assert.deepEqual(windowsLike.el('portSelect').options.map(o => o.value), ['auto', 'COM17']);
  tests.push('serial list denoise: legacy ttyS ports fold by default, expand on demand, and stay hidden when absent');

  // ---- 8. 五个标签页只切换可见性 ----
  const tabPairs = [['tabSerialBtn', 'panelSerial'], ['tabControlBtn', 'panelControl'],
    ['tabRecordBtn', 'panelRecord'], ['tabSceneBtn', 'panelScene'], ['tabLogBtn', 'panelLog']];
  const beforeTabs = e.calls.length;
  for (const [tabId, panelId] of tabPairs) {
    await e.click(tabId);
    assert.equal(e.el(panelId).hidden, false, panelId + ' 应可见');
    for (const [, otherPanel] of tabPairs) {
      if (otherPanel !== panelId) assert.equal(e.el(otherPanel).hidden, true, otherPanel + ' 应隐藏');
    }
    assert(e.el(tabId).className.includes('active'));
  }
  await e.click('tabSerialBtn');
  assert.equal(e.calls.length, beforeTabs, '标签切换不得产生任何网络请求');
  tests.push('five tabs switch panel visibility only and never trigger a request');

  // ---- 9. 预设点位：应用只填目标与虚影 ----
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

  // ---- 10. 连接从臂：读回、预设保存与删除 ----
  await e.click('connectBtn');
  assert.equal(e.el('joint-raw-0').textContent, 'raw 2048');
  assert(e.el('joint-meta-0').textContent.includes('777'));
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

  // Previously saved custom poses remain unchanged after a device change.
  const oldPreset = {id:'old-fixture', name:'旧夹爪点位', raw:[2048,2048,2048,2048,2048,1950], builtin:false};
  e.data.presets.push(oldPreset);
  e.data.limits.joints[5].min = 1983;
  const adaptedRest = e.data.presets.find(p => p.id === 'builtin_rest');
  adaptedRest.raw[5] = 1983;
  adaptedRest.adapted_joints = ['gripper'];
  await e.poll();
  const newRestButton = e.el('presetButtons').children.find(b => b.dataset.presetId === 'builtin_rest');
  await newRestButton.emit('click');
  assert.equal(e.el('slider-5').value, '1983');
  assert.match(e.el('presetStatus').textContent, /已按本机限位适配.*夹爪/);
  const oldButton = e.el('presetButtons').children.find(b => b.dataset.presetId === oldPreset.id);
  assert.match(oldButton.textContent, /超限/);
  await oldButton.emit('click');
  assert.match(e.el('presetStatus').textContent, /夹爪 1950.*1983.*不是限位采错/);
  assert.equal(e.el('target-5').value, '1983');
  assert.equal(e.el('presetMoveBtn').disabled, true);
  await e.el('presetMoveBtn').emit('click');
  assert.equal(e.posts('/api/target').length, 0);
  tests.push('adapted built-in previews current bounds; invalid custom pose is explained and never loaded or posted');

  // ---- 11. 软启动执行预设需要明确使能 ----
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

  // ---- 12. 7.4V 主臂只读挂载、断开与双臂 3D 同步 ----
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

  const callsBeforeLayout = e.calls.length;
  await e.click('layoutOverlayBtn');
  assert.equal(e.lastViewer('setLayoutMode').mode, 'overlay');
  assert(e.el('layoutOverlayBtn').className.includes('active-view'));
  assert.equal(e.el('layoutModeLabel').textContent, '叠合（同轴对比）');
  await e.click('layoutSideBySideBtn');
  assert.equal(e.lastViewer('setLayoutMode').mode, 'side_by_side');
  assert(e.el('layoutSideBySideBtn').className.includes('active-view'));
  assert.equal(e.calls.length, callsBeforeLayout, '并排/叠合切换不得产生任何网络请求');

  const leaderWrites = e.calls.filter(x => x.init.method === 'POST' && /leader/.test(x.url) && x.url !== '/api/leader/connect' && x.url !== '/api/leader/disconnect');
  assert.equal(leaderWrites.length, 0, '主臂不得出现任何写入型请求');

  await e.click('leaderDisconnectBtn');
  assert.equal(e.posts('/api/leader/disconnect').length, 1);
  assert.equal(e.el('joint-leader-0').hidden, true);
  assert.equal(e.lastViewer('setLeaderPose').raw, null);
  assert.equal(e.lastViewer('setLeaderPose').visible, false);
  tests.push('leader mounts read-only, drives the 3D reference arm, toggles side-by-side/overlay with zero network calls and unmounts without any leader write');

  // ---- 13. 安全跟随门禁 ----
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

  // ---- 14. 离线 3D 轨迹预览：只读 GET，绝不触发 /api/play ----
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

  // ---- 15. 多动作串联工单（真实录制 + 预设，零假物理） ----
  e.data.busy = false;
  await e.poll();
  if (!e.data.armed) {
    await e.checkArm();
    await e.click('armBtn');
  }
  assert.equal(e.data.armed, true, '执行工单前必须已明确使能');
  e.el('productActionType').value = 'recording';
  await e.el('productActionType').emit('change');
  const recordingOption = e.el('productActionSelect').options.find(option => option.value);
  assert(recordingOption, 'recording option missing');
  e.el('productActionSelect').value = recordingOption.value;
  await e.click('productAddBtn');
  e.el('productActionType').value = 'preset';
  await e.el('productActionType').emit('change');
  e.el('productActionSelect').value = 'builtin_center';
  await e.click('productAddBtn');
  e.el('productLoops').value = '2';
  assert.equal(e.el('productActionList').children.length, 2);
  await e.click('productRunBtn');
  const productCall = e.posts('/api/product/run')[0];
  assert(productCall, 'product order must post /api/product/run');
  assert.equal(productCall.body.loops, 2);
  assert.deepEqual(productCall.body.actions.map(a => a.type), ['recording', 'preset']);
  e.data.busy = false;
  e.data.playback = {active:false, paused:false, index:0, total:0};
  e.data.product = {active:false, actions: productCall.body.actions, loops:2, segments:4, remaining:0,
    max_tracking_error_deg:0.6, summary:{duration_s:8.4, segments:4, max_tracking_error_deg:0.6,
      soft_limit_hit:false, loops:2, action_count:2, aborted:false}};
  await e.poll();
  assert(e.el('productStatus').textContent.includes('本回合统计'));
  assert(e.el('productStatus').textContent.includes('动作段数 4'));
  assert(e.el('productStatus').textContent.includes('触及软限位 否'));
  tests.push('product order chains recordings and presets with loop count and renders one concise round summary');

  // ---- 16. 跟随死区/平滑与边跟边录 ----
  if (!e.data.armed) {
    await e.checkArm();
    await e.click('armBtn');
  }
  e.el('teleopFollowToggle').checked = true;
  await e.el('teleopFollowToggle').emit('change');
  await flush();
  assert.equal(e.data.teleop.follow_enabled, true);
  e.el('followDeadbandInput').value = '12';
  e.el('followSmoothingInput').value = '0.25';
  await e.click('followConfigBtn');
  const followConfigCall = e.posts('/api/teleop/config')[0];
  assert(followConfigCall, 'follow config POST missing');
  assert.equal(followConfigCall.body.deadband_raw, 12);
  assert.equal(followConfigCall.body.smoothing, 0.25);
  assert.equal(e.data.settings.follow_deadband_raw, 12);
  assert.equal(e.el('followRecordToggle').disabled, false);
  e.el('followRecordName').value = '跟随工单';
  e.el('followRecordToggle').checked = true;
  await e.el('followRecordToggle').emit('change');
  await flush();
  const followRecordCall = e.posts('/api/teleop/record')[0];
  assert(followRecordCall, 'follow recording POST missing');
  assert.equal(followRecordCall.body.name, '跟随工单');
  assert.equal(e.data.recording.follow, true);
  assert(e.el('followRecordStatus').textContent.includes('边跟边录中'));
  e.el('followRecordToggle').checked = false;
  await e.el('followRecordToggle').emit('change');
  await flush();
  assert(e.posts('/api/record/stop').length >= 1, 'stopping follow recording must save');
  tests.push('follow deadband/smoothing are configurable and follow-and-record starts and saves without any leader write');

  // ---- 17. 录制重命名与删除 ----
  await e.poll();
  e.el('recordingSelect').value = 'b'.repeat(32);
  await e.el('recordingSelect').emit('change');
  await flush();
  e.el('recordingNameInput').value = '重命名后的动作';
  await e.click('renameRecordingBtn');
  const renameCall = e.posts('/api/recordings/rename')[0];
  assert(renameCall, 'rename POST missing');
  assert.equal(renameCall.body.recording_id, 'b'.repeat(32));
  assert.equal(renameCall.body.name, '重命名后的动作');
  const renamed = e.calls.filter(x => x.url === '/api/recordings' && x.init.method === 'GET');
  assert(renamed.length >= 2, 'rename must refresh the recording list');
  e.el('recordingSelect').value = 'b'.repeat(32);
  await e.el('recordingSelect').emit('change');
  await e.click('deleteRecordingBtn');
  const deleteCall = e.posts('/api/recordings/delete')[0];
  assert(deleteCall, 'delete POST missing');
  assert.equal(deleteCall.body.recording_id, 'b'.repeat(32));
  tests.push('recording rename and delete are exposed in the UI and refresh the list');

  assert(e.calls.filter(x => x.init.method === 'POST').every(x => x.init.headers['X-SO101-Token'] === 'test-csrf-token' && x.body.client_id === 'fixture-client'));
  tests.push('all mutations carry the CSRF token and per-tab owner');

  // ---- 17a. 自由摄像头显示区：启动零媒体调用 + 首页默认展开 + 默认双卡兼容 ID ----
  const mockVideoDevices = [
    {kind: 'videoinput', deviceId: 'dev-top-200w', label: 'UVC 200W 顶视'},
    {kind: 'videoinput', deviceId: 'dev-wrist-100w', label: 'UVC 100W 腕部'},
    {kind: 'videoinput', deviceId: 'dev-side-cam3', label: 'UVC 侧视工位'},
    {kind: 'audioinput', deviceId: 'mic-ignored', label: 'USB 麦克风（应过滤）'},
  ];
  const makeFakeStreamFactory = (bucket) => async (constraints) => {
    const tracks = [
      {kind: 'video', stopped: false, stop() { this.stopped = true; }},
      {kind: 'video', stopped: false, stop() { this.stopped = true; }},
    ];
    const stream = {
      id: 'fake-stream-' + (bucket.length + 1),
      constraints: clone(constraints),
      tracks,
      getTracks() { return tracks; },
    };
    bucket.push(stream);
    return stream;
  };
  const cardHeadingText = (cardNode) => {
    const head = cardNode.children.find(n => n.className.split(' ').includes('camera-card-head'));
    const titleWrap = head && head.children.find(n => n.className.split(' ').includes('camera-card-title'));
    const h3 = titleWrap && titleWrap.children.find(n => n.tagName === 'h3');
    return h3 ? h3.textContent : '';
  };

  const camStreams = [];
  const camEnv = environment({
    storage: makeStorage(),
    devices: mockVideoDevices,
    getUserMedia: makeFakeStreamFactory(camStreams),
    mockCanvas: true,
  });
  await flush();
  assert.equal(camEnv.mediaCalls.length, 0, '启动阶段严禁调用任何 mediaDevices 接口');
  assert.equal(camEnv.el('cameraDock').hidden, false, '首页相机区必须默认展开');
  assert.equal(camEnv.el('cameraDockToggleBtn').textContent, '收起相机');
  assert.equal(camEnv.el('cameraCountBadge').textContent, '2 路');
  assert.equal(camEnv.el('cameraCardList').children.length, 2);
  assert.deepEqual(camEnv.el('cameraCardList').children.map(cardHeadingText), ['200W 顶视', '100W 腕部']);
  for (const compatId of [
    'camera-card-top', 'uvcTopSelect', 'uvcTopVideo', 'uvcTopPlaceholder', 'uvcTopStartBtn', 'uvcTopStopBtn',
    'camera-mirror-top', 'camera-snap-top',
    'camera-card-wrist', 'uvcWristSelect', 'uvcWristVideo', 'uvcWristPlaceholder', 'uvcWristStartBtn', 'uvcWristStopBtn',
    'camera-mirror-wrist', 'camera-snap-wrist',
  ]) {
    assert(camEnv.el(compatId), '默认双卡缺少兼容 DOM ID: ' + compatId);
  }
  assert.equal(camEnv.doc.getElementById('camera-del-top'), null, '200W 顶视主通道不得有删除按钮');
  assert.equal(camEnv.doc.getElementById('camera-del-wrist'), null, '100W 腕部主通道不得有删除按钮');
  assert.equal(camEnv.el('uvcTopVideo').hidden, true);
  assert(camEnv.el('uvcTopVideo').className.includes('mirrored'));
  assert.equal(camEnv.el('uvcTopStopBtn').disabled, true);
  assert.equal(camEnv.el('camera-snap-top').disabled, true);
  tests.push('camera dock: opens by default on startup with zero media calls and keeps 2 default cards with uvcTop*/uvcWrist* compatibility');

  // ---- 17b. 自由添加第 3 路与第 4 路摄像头（具名点击 + 空名回车自动命名，零网络、零媒体调用） ----
  const callsBeforeFreeAdd = camEnv.calls.length;
  camEnv.el('cameraNameInput').value = '侧视工位';
  await camEnv.click('cameraAddBtn');
  assert.equal(camEnv.el('cameraNameInput').value, '');
  assert.equal(camEnv.el('cameraCardList').children.length, 3);
  assert.equal(camEnv.el('cameraCountBadge').textContent, '3 路');
  assert.equal(cardHeadingText(camEnv.el('camera-card-cam_3')), '侧视工位');
  assert(camEnv.el('camera-select-cam_3'));
  assert(camEnv.el('camera-video-cam_3'));
  assert(camEnv.el('camera-placeholder-cam_3'));
  assert(camEnv.el('camera-start-cam_3'));
  assert(camEnv.el('camera-stop-cam_3').disabled);
  assert(camEnv.el('camera-snap-cam_3').disabled);
  assert.equal(camEnv.calls.length, callsBeforeFreeAdd, '添加第 3 路摄像头不得产生任何网络请求');
  assert.equal(camEnv.mediaCalls.length, 0, '添加第 3 路摄像头不得触发 getUserMedia');

  let enterPrevented = false;
  camEnv.el('cameraNameInput').value = '   ';
  await camEnv.el('cameraNameInput').emit('keydown', {key: 'Enter', preventDefault() { enterPrevented = true; }});
  await flush();
  assert.equal(enterPrevented, true, '输入框回车添加应 preventDefault');
  assert.equal(camEnv.el('cameraCardList').children.length, 4);
  assert.equal(camEnv.el('cameraCountBadge').textContent, '4 路');
  assert.equal(cardHeadingText(camEnv.el('camera-card-cam_4')), '摄像头 4');
  assert.equal(camEnv.calls.length, callsBeforeFreeAdd, '添加第 4 路摄像头不得产生任何网络请求');
  assert.equal(camEnv.mediaCalls.length, 0, '添加第 4 路摄像头不得触发任何媒体接口');
  tests.push('camera dock free add: adds named 3rd and auto-named 4th cameras via button and Enter with zero network or media calls');

  // ---- 17c. 刷新设备、开启流、单卡/全局镜像、抓拍 PNG（含镜像翻转）与删除释放轨道 ----
  const callsBeforeStreamOps = camEnv.calls.length;
  await camEnv.click('uvcRefreshBtn');
  assert(camEnv.mediaCalls.includes('enumerateDevices'), '点击刷新设备应调用 enumerateDevices');
  assert(camEnv.el('uvcStatus').textContent.includes('已枚举 3 个视频输入设备'));
  for (const selectId of ['uvcTopSelect', 'uvcWristSelect', 'camera-select-cam_3', 'camera-select-cam_4']) {
    assert.deepEqual(
      camEnv.el(selectId).options.map(o => o.value),
      ['', 'dev-top-200w', 'dev-wrist-100w', 'dev-side-cam3'],
      selectId + ' 应填入全部 3 路 videoinput 且过滤音频设备'
    );
  }

  await camEnv.change('camera-select-cam_3', 'dev-side-cam3');
  await camEnv.click('camera-start-cam_3');
  const gumReqs = camEnv.mediaRequests.filter(r => r.method === 'getUserMedia');
  assert.equal(gumReqs.length, 1);
  assert.equal(gumReqs[0].constraints.audio, false);
  assert.equal(gumReqs[0].constraints.video.deviceId.exact, 'dev-side-cam3');
  assert.equal(camStreams.length, 1);
  const stream3 = camStreams[0];
  assert.equal(camEnv.el('camera-video-cam_3').srcObject, stream3);
  assert.equal(camEnv.el('camera-video-cam_3').hidden, false);
  assert.equal(camEnv.el('camera-placeholder-cam_3').hidden, true);
  assert.equal(camEnv.el('camera-start-cam_3').disabled, true);
  assert.equal(camEnv.el('camera-stop-cam_3').disabled, false);
  assert.equal(camEnv.el('camera-snap-cam_3').disabled, false);
  assert.equal(camEnv.el('camera-badge-cam_3').textContent, '预览中');

  // 镜像态抓拍 PNG：验证水平翻转 translate + scale(-1, 1) + drawImage + toDataURL('image/png')
  assert(camEnv.el('camera-video-cam_3').className.includes('mirrored'));
  assert(camEnv.el('camera-mirror-cam_3').className.includes('active-view'));
  assert.equal(camEnv.el('uvcMirrorToggle').checked, true);
  camEnv.canvasOps.length = 0;
  await camEnv.click('camera-snap-cam_3');
  assert(camEnv.canvasOps.some(o => o.op === 'translate' && o.x === 1280 && o.y === 0), '镜像抓拍应先 translate(width, 0)');
  assert(camEnv.canvasOps.some(o => o.op === 'scale' && o.x === -1 && o.y === 1), '镜像抓拍应调用 scale(-1, 1)');
  assert(camEnv.canvasOps.some(o => o.op === 'drawImage' && o.sourceId === 'camera-video-cam_3' && o.dw === 1280 && o.dh === 720));
  assert(camEnv.canvasOps.some(o => o.op === 'toDataURL' && o.mime === 'image/png'));
  assert(camEnv.el('uvcStatus').textContent.includes('已抓拍 PNG'));
  assert.equal(camEnv.downloads.length, 1);
  assert(camEnv.downloads[0].download.endsWith('.png'));

  // 单卡切换取消镜像 -> 同步取消全局勾选；非镜像抓拍不触发 scale(-1, 1)
  await camEnv.click('camera-mirror-cam_3');
  assert(!camEnv.el('camera-video-cam_3').className.includes('mirrored'));
  assert(!camEnv.el('camera-mirror-cam_3').className.includes('active-view'));
  assert.equal(camEnv.el('uvcMirrorToggle').checked, false, '存在未镜像卡片时全局镜像应为 false');
  camEnv.canvasOps.length = 0;
  await camEnv.click('camera-snap-cam_3');
  assert(!camEnv.canvasOps.some(o => o.op === 'scale'), '非镜像抓拍不应触发水平翻转');
  assert(camEnv.canvasOps.some(o => o.op === 'drawImage' && o.sourceId === 'camera-video-cam_3'));
  assert(camEnv.canvasOps.some(o => o.op === 'toDataURL' && o.mime === 'image/png'));
  assert.equal(camEnv.downloads.length, 2);

  // 全局镜像开关批量同步全部卡片
  camEnv.el('uvcMirrorToggle').checked = true;
  await camEnv.el('uvcMirrorToggle').emit('change');
  await flush();
  for (const [vid, mBtn] of [
    ['uvcTopVideo', 'camera-mirror-top'],
    ['uvcWristVideo', 'camera-mirror-wrist'],
    ['camera-video-cam_3', 'camera-mirror-cam_3'],
    ['camera-video-cam_4', 'camera-mirror-cam_4'],
  ]) {
    assert(camEnv.el(vid).className.includes('mirrored'), vid + ' 应开启 mirrored');
    assert(camEnv.el(mBtn).className.includes('active-view'), mBtn + ' 应同步 active-view');
  }
  camEnv.el('uvcMirrorToggle').checked = false;
  await camEnv.el('uvcMirrorToggle').emit('change');
  await flush();
  assert(!camEnv.el('uvcTopVideo').className.includes('mirrored'));
  assert(!camEnv.el('camera-video-cam_3').className.includes('mirrored'));
  assert(!camEnv.el('camera-mirror-cam_3').className.includes('active-view'));

  // 删除正在预览的第 3 路：必须释放 MediaStream 全部轨道并彻底清理旧 DOM ID
  assert(stream3.tracks.every(t => t.stopped === false));
  await camEnv.click('camera-del-cam_3');
  assert(stream3.tracks.every(t => t.stopped === true), '删除活动摄像头必须停止该路 MediaStream 全部轨道');
  assert.equal(camEnv.el('cameraCardList').children.length, 3);
  assert.equal(camEnv.el('cameraCountBadge').textContent, '3 路');
  assert.equal(camEnv.doc.getElementById('camera-card-cam_3'), null, '已删除卡片 ID 不得残留');
  assert.equal(camEnv.doc.getElementById('camera-video-cam_3'), null, '已删除视频节点 ID 不得残留');
  assert.equal(camEnv.doc.getElementById('camera-start-cam_3'), null, '已删除按钮 ID 不得残留');
  assert.equal(camEnv.calls.length, callsBeforeStreamOps, '刷新/开启/镜像/抓拍/删除均不得产生任何网络请求');
  assert(camEnv.calls.every(c => !c.url.includes('/api/cameras')), '全程严禁请求 /api/cameras');
  tests.push('camera dock stream lifecycle: enumerates devices, starts chosen deviceId, syncs per-card/global mirror, captures PNG with flip, and stops all tracks on delete');

  // ---- 17d. localStorage 持久化、重载恢复（不自动拉流）、折叠/展开与恢复默认 ----
  const persistStorage = makeStorage();
  const persistStreams = [];
  const pEnv = environment({
    storage: persistStorage,
    devices: mockVideoDevices,
    getUserMedia: makeFakeStreamFactory(persistStreams),
    mockCanvas: true,
  });
  await flush();
  const pCallsBefore = pEnv.calls.length;
  pEnv.el('cameraNameInput').value = '特写工位';
  await pEnv.click('cameraAddBtn');
  await pEnv.click('uvcRefreshBtn');
  await pEnv.change('camera-select-cam_3', 'dev-side-cam3');
  await pEnv.click('camera-mirror-cam_3');
  await pEnv.click('cameraDockToggleBtn');
  assert.equal(pEnv.el('cameraDock').hidden, true);
  assert.equal(pEnv.el('cameraDockToggleBtn').textContent, '展开相机 (3)');
  const savedCamPayload = JSON.parse(persistStorage.getItem(CAMERA_STORAGE_KEY) || 'null');
  assert(savedCamPayload, '摄像头配置必须持久化到 localStorage');
  assert.equal(savedCamPayload.dockOpen, false);
  assert.equal(savedCamPayload.cameras.length, 3);
  assert.deepEqual(savedCamPayload.cameras[2], {
    id: 'cam_3', name: '特写工位', deviceId: 'dev-side-cam3', mirror: false,
  });
  assert.equal(pEnv.calls.length, pCallsBefore, '持久化与收起操作不得产生任何网络请求');

  // 同一 storage 重建新环境：验证完整恢复且绝不自动调用媒体接口
  const reloadedStreams = [];
  const reloadedCamEnv = environment({
    storage: persistStorage,
    devices: mockVideoDevices,
    getUserMedia: makeFakeStreamFactory(reloadedStreams),
    mockCanvas: true,
  });
  await flush();
  const reloadCallsBefore = reloadedCamEnv.calls.length;
  assert.equal(reloadedCamEnv.mediaCalls.length, 0, '重载恢复配置阶段严禁自动调用 getUserMedia 或 enumerateDevices');
  assert.equal(reloadedCamEnv.el('cameraDock').hidden, true, '重载后必须恢复收起状态');
  assert.equal(reloadedCamEnv.el('cameraDockToggleBtn').textContent, '展开相机 (3)');
  assert.equal(reloadedCamEnv.el('cameraCountBadge').textContent, '3 路');
  assert.equal(reloadedCamEnv.el('cameraCardList').children.length, 3);
  assert.equal(cardHeadingText(reloadedCamEnv.el('camera-card-cam_3')), '特写工位');
  assert.equal(reloadedCamEnv.el('camera-select-cam_3').value, 'dev-side-cam3');
  assert(!reloadedCamEnv.el('camera-video-cam_3').className.includes('mirrored'));
  assert(!reloadedCamEnv.el('camera-mirror-cam_3').className.includes('active-view'));
  assert.equal(reloadedCamEnv.el('uvcMirrorToggle').checked, false);

  // 通过抽屉内按钮展开相机区，启动流后点击恢复默认：验证流释放 + 恢复默认双卡并写回存储
  await reloadedCamEnv.click('uvcDrawerOpenDockBtn');
  assert.equal(reloadedCamEnv.el('cameraDock').hidden, false);
  assert.equal(reloadedCamEnv.el('cameraDockToggleBtn').textContent, '收起相机');
  assert.equal(JSON.parse(persistStorage.getItem(CAMERA_STORAGE_KEY)).dockOpen, true);

  await reloadedCamEnv.click('camera-start-cam_3');
  assert.equal(reloadedStreams.length, 1);
  assert(reloadedStreams[0].tracks.every(t => t.stopped === false));

  await reloadedCamEnv.click('cameraResetBtn');
  assert(reloadedStreams[0].tracks.every(t => t.stopped === true), '恢复默认必须先释放所有活动流轨道');
  assert.equal(reloadedCamEnv.el('cameraCardList').children.length, 2);
  assert.equal(reloadedCamEnv.el('cameraCountBadge').textContent, '2 路');
  assert.equal(reloadedCamEnv.doc.getElementById('camera-card-cam_3'), null);
  assert(reloadedCamEnv.el('uvcTopStartBtn'));
  assert(reloadedCamEnv.el('uvcWristStartBtn'));
  const resetCamPayload = JSON.parse(persistStorage.getItem(CAMERA_STORAGE_KEY));
  assert.equal(resetCamPayload.dockOpen, true);
  assert.equal(resetCamPayload.cameras.length, 2);
  assert.deepEqual(resetCamPayload.cameras.map(c => c.id), ['top', 'wrist']);
  assert(resetCamPayload.cameras.every(c => c.mirror === true && c.deviceId === ''));
  assert.equal(reloadedCamEnv.calls.length, reloadCallsBefore, '展开、拉流与恢复默认全程零网络请求');
  assert(reloadedCamEnv.calls.every(c => !c.url.includes('/api/cameras')), '全程严禁请求 /api/cameras');
  tests.push('camera dock persistence: restores added camera/device/mirror/collapsed state on reload with zero media calls, expands via drawer button, and reset stops streams and restores 2 defaults');

  // ---- 17e. 3D 顶视显隐 + 3D 自定义相机增删 POV + UVC 双开避让与降级 ----
  const cam3dStorage = makeStorage();
  const cam3dEnv = environment({storage: cam3dStorage});
  await flush();
  await cam3dEnv.click('viewOverheadPovBtn');
  assert.equal(cam3dEnv.lastViewer('setCameraView').view, 'overhead_pov');
  cam3dEnv.el('overheadCamToggle').checked = false;
  await cam3dEnv.el('overheadCamToggle').emit('change');
  await flush();
  assert.equal(cam3dEnv.lastViewer('setOverheadCameraVisible').visible, false);
  assert.equal(cam3dEnv.el('viewOverheadPovBtn').disabled, true);
  assert.equal(cam3dEnv.lastViewer('setCameraView').view, 'iso', '隐藏 3D 顶视相机应自动退出顶视 POV');

  cam3dEnv.el('custom3dCamNameInput').value = '右侧特写';
  await cam3dEnv.click('addCustom3dCamBtn');
  await flush();
  assert(cam3dEnv.el('custom-3d-cam-row-cam3d_1'));
  await cam3dEnv.click('custom-3d-cam-pov-cam3d_1');
  assert.equal(cam3dEnv.lastViewer('setCameraView').view, 'custom_pov:cam3d_1');
  await cam3dEnv.change('custom3dXInput', '-180');
  assert.equal(cam3dEnv.lastViewer('setSceneLayout').layout.customCameras[0].xMm, -180);
  await cam3dEnv.click('custom-3d-cam-del-cam3d_1');
  assert.equal(cam3dEnv.doc.getElementById('custom-3d-cam-row-cam3d_1'), null);
  assert.equal(cam3dEnv.lastViewer('setCameraView').view, 'iso', '删除当前 POV 的 3D 相机应退回自由视角');

  const dualStreams = [];
  const dualEnv = environment({
    storage: makeStorage(),
    devices: [
      {kind: 'videoinput', deviceId: 'dev-a', label: 'C20-C28B-1.0'},
      {kind: 'videoinput', deviceId: 'dev-b', label: '2M'},
    ],
    getUserMedia: async (constraints) => {
      const vid = constraints && constraints.video;
      if (vid && vid.deviceId && vid.deviceId.exact === 'dev-b' && vid.width && vid.width.ideal === 1280) {
        const err = new Error('1280x720 unsupported');
        err.name = 'OverconstrainedError';
        throw err;
      }
      const chosenId = (vid && vid.deviceId && vid.deviceId.exact) || 'dev-a';
      const track = {stopped: false, stop() { this.stopped = true; }, getSettings() { return {deviceId: chosenId}; }};
      const stream = {tracks: [track], getTracks() { return this.tracks; }, getVideoTracks() { return this.tracks; }};
      dualStreams.push({chosenId, stream});
      return stream;
    },
  });
  await flush();
  await dualEnv.click('uvcTopStartBtn');
  assert(dualEnv.mediaCalls.includes('enumerateDevices'), '首次开启应自动刷新设备列表');
  await dualEnv.click('uvcWristStartBtn');
  assert.equal(dualStreams.length, 2, '腕部未指定设备时应自动避开已占用的 dev-a 并降级分辨率成功打开 dev-b');
  assert.equal(dualStreams[0].chosenId, 'dev-a');
  assert.equal(dualStreams[1].chosenId, 'dev-b');
  tests.push('3D camera toggles/custom props and UVC auto-enumerate, occupied-device avoidance & resolution fallback pass offline');

  // ---- 18. 静态红线与伪物理反回归审计 ----
  const html = fs.readFileSync(root + '/static/index.html', 'utf8');
  const css = fs.readFileSync(root + '/static/style.css', 'utf8');
  const app = fs.readFileSync(root + '/static/app.js', 'utf8');
  const viewerSource = fs.readFileSync(root + '/static/so101_viewer.js', 'utf8');
  const emoji = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}]/u;
  const auditFailures = [];
  const audit = (label, check) => {
    try { check(); } catch (error) { auditFailures.push(label + '：' + (error && error.message ? error.message : String(error))); }
  };

  audit('零 Emoji / 零外链', () => {
    for (const [name, source] of [['index.html', html], ['style.css', css], ['app.js', app], ['so101_viewer.js', viewerSource]]) {
      assert(!emoji.test(source), name + ' contains emoji');
      assert(!/https?:\/\//.test(source), name + ' contains an external URL');
    }
  });
  audit('零渐变 / 零内联样式脚本', () => {
    assert(!/linear-gradient|radial-gradient/.test(css), 'style.css must stay gradient free');
    assert(!/<style/i.test(html), 'index.html must not ship inline style');
    for (const tag of html.match(/<script[^>]*>/g) || []) assert(/src=/.test(tag), 'inline script is not allowed: ' + tag);
    assert(/^\s*"use strict"/.test(app));
  });
  audit('本地 vendor 依赖', () => {
    assert(viewerSource.includes('./vendor/three.module.js'));
    assert(viewerSource.includes('./vendor/OrbitControls.js'));
  });
  audit('五个标签页与面板齐全', () => {
    for (const id of ['panelSerial', 'panelControl', 'panelRecord', 'panelScene', 'panelLog']) {
      assert(html.includes('id="' + id + '"'), 'missing tab panel ' + id);
    }
    for (const id of ['tabSerialBtn', 'tabControlBtn', 'tabRecordBtn', 'tabSceneBtn', 'tabLogBtn']) {
      assert(html.includes('id="' + id + '"'), 'missing tab button ' + id);
    }
    assert(!html.includes('panelWorkcell'), '假工位面板必须移除');
    assert(!html.includes('panelCamera'), '独立腕部相机大页必须移除');
  });
  audit('桌面单屏零滚动', () => {
    const desktopBlock = css.slice(css.indexOf('@media (min-width: 1024px)'));
    assert(desktopBlock.length > 0, 'style.css missing desktop >=1024 fixed layout block');
    assert(/overflow:\s*hidden/.test(desktopBlock), 'desktop layout must hide page overflow');
    assert(/height:\s*calc\(100vh - 48px\)/.test(desktopBlock), 'shell must fit inside 100vh minus topbar');
  });
  audit('六轴卡片防折行样式', () => {
    assert(/\.joint-title[^}]*flex-wrap:\s*nowrap/.test(css), '.joint-title 必须 nowrap');
    assert(/\.joint-title h3[^}]*white-space:\s*nowrap/.test(css), '.joint-title h3 必须 nowrap');
    assert(/\.joint-meta[^}]*text-overflow:\s*ellipsis/.test(css), '.joint-meta 必须省略号');
  });
  audit('零假物理残余', () => {
    for (const token of ['obstacleHeight', 'solveWorkcellIK', 'buildWorkcellWaypoints', 'setWorkcellConfig']) {
      for (const [name, source] of [['index.html', html], ['app.js', app], ['so101_viewer.js', viewerSource]]) {
        assert(!source.includes(token), name + ' 仍残留伪物理标识 ' + token);
      }
    }
    assert(!app.includes('/api/trajectory'), 'app.js 不得再下发假工位轨迹');
    assert(!app.includes('/api/cameras'), 'app.js 不得再请求后端摄像头接口');
  });
  if (auditFailures.length) tests.push('static audit FAILED: ' + auditFailures.length + ' 项');
  else tests.push('static audit: no external URL, no gradient, no emoji, no inline script or style, local vendor imports only, zero fake physics residue');

  const report = {environment:'Node.js VM + minimal DOM/API fixture; not a real browser, WebGL surface or serial bus',
    passed:tests, count:tests.length, auditFailures};
  console.log(JSON.stringify(report, null, 2));
  if (auditFailures.length) process.exitCode = 1;
})().catch(error => { console.error(error); process.exitCode = 1; });
