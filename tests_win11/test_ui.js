// Build-time behavioral checks: executes production JS in a minimal DOM + API fixture.
// This is not browser rendering or a hardware test.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const root = require('node:path').resolve(__dirname, '../release_win11');
const tests = [];
const clone = x => structuredClone(x);
const flush = async () => { for (let n = 0; n < 12; n++) await new Promise(setImmediate); };
const gate = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return {promise, resolve}; };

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
  const win = {listeners: {}, addEventListener(type, callback) { (this.listeners[type] ||= []).push(callback); },
    emit(type, event = {}) { for (const f of this.listeners[type] || []) f(event); }};
  parse(doc, fs.readFileSync(root + '/static/index.html', 'utf8'));
  const jointNames = ['shoulder_pan','shoulder_lift','elbow_flex','wrist_flex','wrist_roll','gripper'];
  const motors = jointNames.map((name, index) => ({name,id:index+1,model:777,raw:2048,encoder_deg:180,
    torque_enabled:0,homing_offset:index-3,min_angle_limit:512,max_angle_limit:3584,operating_mode:0}));
  const data = {connected:false,armed:false,estop_latched:false,mode:'disconnected',busy:false,error:'',port:'',motors:[],
    limits:{ready:false,reason:'没有已确认的软件限位',joints:[]},motion_ready:false,motion_block_reason:'没有已确认的软件限位',
    recording:{active:false,samples:0},playback:{active:false,paused:false,index:0,total:0},
    settings:{max_velocity_deg_s:15,max_acceleration_deg_s2:30,soft_start_s:3},last_unload_verified:null,last_unload_error:'',feedback_age_s:0};
  const calls = []; const intervals = {}; const recordings = []; let statusGate = null; let armGate = null;
  function release(clear = true) {
    data.armed = false; data.busy = false; data.motors.forEach(m => {m.torque_enabled=0;});
    data.last_unload_verified = data.connected;
    data.last_unload_error = data.connected ? '' : '未连接，无法确认卸力；请在现场检查供电';
    if (clear) data.playback={active:false,paused:false,index:0,total:0};
  }
  async function fetch(url, init) {
    calls.push({url, init:clone({...init,signal:undefined}), body:init.body ? JSON.parse(init.body) : undefined});
    let payload;
    if (init.method === 'GET') {
      if (url === '/api/status') {
        payload={ok:true,state:clone(data),csrf_token:'test-csrf-token'};
        if (statusGate) { const hold=statusGate; statusGate=null; await hold.promise; }
      } else if (url === '/api/ports') payload={ok:true,ports:[{device:'COM17',description:'in-memory fixture'}]};
      else if (url === '/api/recordings') payload={ok:true,recordings:clone(recordings)};
      else throw Error('Unexpected GET '+url);
    } else {
      assert.equal(init.headers['X-SO101-Token'],'test-csrf-token');
      const body=JSON.parse(init.body); assert.equal(typeof body.client_id,'string');
      let result = {};
      if (url === '/api/connect') { data.connected=true;data.port='COM17';data.motors=clone(motors); }
      else if (url === '/api/disconnect') {release();data.connected=false;}
      else if (url === '/api/arm') {assert.equal(body.confirm,true);assert(data.motion_ready);data.armed=true;data.motors.forEach(m=>{m.torque_enabled=1;});data.last_unload_verified=null;}
      else if (url === '/api/estop') {data.estop_latched=true;release();}
      else if (url === '/api/reset-estop') {data.estop_latched=false;data.error='';}
      else if (url === '/api/disarm' || url === '/api/stop') release();
      else if (url === '/api/heartbeat') {assert(data.armed);}
      else if (url === '/api/jog' || url === '/api/target') {assert(data.armed);data.busy=true;}
      else if (url === '/api/snapshot') {result={path:'data/snapshots/snapshot_new.json',name:'snapshot_new.json'};}
      else if (url === '/api/record/start') {assert(!data.armed);data.recording={active:true,name:body.name,samples:5};}
      else if (url === '/api/record/stop') {recordings.push({id:'a'.repeat(32),name:data.recording.name,samples:5});data.recording={active:false};}
      else if (url === '/api/play') {assert(data.armed);data.playback={active:true,paused:false,index:0,total:5};data.busy=true;}
      else if (url === '/api/pause') {release(false);data.playback.active=false;data.playback.paused=true;}
      else if (url === '/api/resume') {assert(data.armed);assert(data.playback.paused);data.playback.paused=false;data.playback.active=true;data.busy=true;}
      else throw Error('Unexpected POST '+url);
      payload={ok:true,result,state:clone(data),...result};
      if (url === '/api/arm' && armGate) {const hold=armGate;armGate=null;await hold.promise;}
    }
    return {ok:true,status:200,json:async()=>clone(payload)};
  }
  const ctx={document:doc,window:win,console,fetch,crypto:{randomUUID:()=> 'fixture-client'},
    sessionStorage:{getItem:()=>null,setItem:()=>{}},AbortController,
    Option:function(text,value){const el=new Element(null,'option');el.textContent=text;el.value=value;return el;},
    Date,Math,Number,String,JSON,Promise,Error,RegExp,setTimeout,clearTimeout,
    setInterval:(fn,period)=>{intervals[period]=fn;return period;},clearInterval:()=>{}};
  vm.runInNewContext(fs.readFileSync(root+'/static/app.js','utf8'),ctx,{filename:'release_win11/static/app.js'});
  const el=id=>{const node=doc.getElementById(id);assert(node,'Missing DOM id '+id);return node;};
  return {doc,win,data,calls,intervals,el,
    async click(id) {assert(!el(id).disabled,id+' disabled');await el(id).emit('click');await flush();},
    async checkArm() {el('armConfirm').checked=true;await el('armConfirm').emit('change');},
    async allowMotion() {data.motion_ready=true;data.limits={ready:true,reason:'',joints:jointNames.map((name,i)=>({name,id:i+1,min:512,max:3584}))};data.motion_block_reason='';await intervals[500]();await flush();},
    holdStatus(g){statusGate=g;},holdArm(g){armGate=g;},
  };
}

(async()=>{
  const e=environment();await flush();
  assert.equal(e.calls.filter(x=>x.init.method==='POST').length,0);
  assert.equal(e.doc.querySelectorAll('.jog').length,12);
  assert(!e.doc.nodes.some(node=>node.tagName==='input' && node.type==='password'));
  assert(!e.el('estopBtn').disabled);
  assert.equal(e.el('connectionBadge').textContent,'未连接');
  tests.push('startup: no mutation/connection/arm; six axis controls; no login');

  await e.click('estopBtn');await flush();
  assert(e.el('unloadFeedback').textContent.includes('未连接'));
  assert(!e.el('estopBtn').disabled);
  await e.click('resetEstopBtn');
  tests.push('disconnected emergency stays clickable and explicitly reports unconfirmed unload');

  await e.click('connectBtn');
  assert.equal(e.el('joint-raw-0').textContent,'raw 2048');
  assert.equal(e.el('joint-offset-0').textContent,'-3');
  assert(e.el('joint-meta-0').textContent.includes('777'));
  assert(e.el('armBtn').disabled);
  assert(!e.el('recordStartBtn').disabled);
  await e.click('snapshotBtn');
  assert(e.el('snapshotResult').textContent.includes('snapshot_new.json'));
  tests.push('null calibration: model/raw/offset readback and snapshot work while arm is blocked');

  e.el('recordName').value='只读动作';await e.click('recordStartBtn');
  assert(e.el('recordStatus').textContent.includes('5 帧'));
  await e.click('recordStopBtn');assert.equal(e.el('recordingSelect').options.length,2);
  assert(!e.calls.some(x=>x.url==='/api/arm'));
  tests.push('null calibration: readonly recording start/stop/list and UTF-8 name');

  await e.allowMotion();await e.checkArm();await e.click('armBtn');
  assert(!e.doc.querySelectorAll('.jog')[0].disabled);
  assert(e.calls.some(x=>x.url==='/api/heartbeat'));
  assert(e.el('motionSettings').textContent.includes('3 秒'));
  tests.push('explicit arm consumes POST state immediately and starts heartbeat');

  const jog=e.doc.querySelectorAll('.jog')[0];await jog.emit('click');await flush();
  assert(e.data.busy);assert(e.doc.querySelectorAll('.jog').every(b=>b.disabled));
  const beats=e.calls.filter(x=>x.url==='/api/heartbeat').length;
  await e.intervals[250]();await flush();
  assert(e.calls.filter(x=>x.url==='/api/heartbeat').length>beats);
  assert(!e.el('estopBtn').disabled);
  await e.click('estopBtn');await flush();
  assert(e.el('unloadFeedback').textContent.includes('六轴力矩均为 0'));
  assert(!e.data.armed);tests.push('busy motion blocks duplicate jog but continues heartbeat; emergency bypasses it');

  await e.click('resetEstopBtn');await e.checkArm();
  const stale=gate();e.holdStatus(stale);const oldPoll=e.intervals[500]();
  await e.click('armBtn');assert(!e.doc.querySelectorAll('.jog')[0].disabled);
  stale.resolve();await oldPoll;await flush();assert(!e.doc.querySelectorAll('.jog')[0].disabled);
  tests.push('stale status response cannot overwrite a newer arm mutation or disable its heartbeat');

  e.el('recordingSelect').value='a'.repeat(32);await e.el('recordingSelect').emit('change');
  await e.click('playBtn');await e.click('pauseBtn');
  assert(e.data.playback.paused && !e.data.armed);
  assert(e.el('resumeBtn').disabled);
  await e.checkArm();await e.click('armBtn');
  assert(!e.el('resumeBtn').disabled);assert(e.doc.querySelectorAll('.jog')[0].disabled);
  await e.click('resumeBtn');assert(e.data.playback.active && !e.data.playback.paused);
  await e.click('stopBtn');assert(!e.data.armed && !e.data.playback.active);
  tests.push('pause releases; resume needs separate explicit arm; paused task blocks jog; stop clears queue');

  await e.checkArm();await e.click('armBtn');
  e.doc.focused=false;e.win.emit('blur');await flush();
  assert(e.data.estop_latched && !e.data.armed);
  const afterBlur=e.calls.filter(x=>x.url==='/api/heartbeat').length;
  await e.intervals[250]();e.doc.focused=true;e.win.emit('focus');await e.intervals[250]();await flush();
  assert.equal(e.calls.filter(x=>x.url==='/api/heartbeat').length,afterBlur);
  assert(!e.el('armConfirm').checked);
  tests.push('blur releases and stops heartbeat; focus return never arms or resumes');

  await e.click('resetEstopBtn');await e.checkArm();
  const armHold=gate();e.holdArm(armHold);const pendingArm=e.click('armBtn');await flush();
  assert(e.data.armed);assert(!e.el('estopBtn').disabled);
  e.doc.focused=false;e.win.emit('blur');await flush();
  assert(!e.data.armed);
  e.doc.focused=true;e.win.emit('focus');
  const duringArm=e.calls.filter(x=>x.url==='/api/heartbeat').length;
  armHold.resolve();await pendingArm;await flush();await e.intervals[250]();
  assert.equal(e.calls.filter(x=>x.url==='/api/heartbeat').length,duringArm);
  assert(e.el('armBtn').disabled);assert(!e.el('armConfirm').checked);
  tests.push('late arm response after blur cannot restart heartbeat, even if focus already returned');

  await e.click('resetEstopBtn');await e.checkArm();await e.click('armBtn');
  e.doc.hidden=true;e.doc.emit('visibilitychange');await flush();
  assert(!e.data.armed && e.data.estop_latched);
  e.doc.hidden=false;e.doc.emit('visibilitychange');await flush();
  assert(!e.data.armed);
  tests.push('visibility hidden releases; becoming visible never restores motion');

  await e.click('disconnectBtn');assert.equal(e.el('joint-raw-0').textContent,'raw —');
  const beforeEscape=e.calls.filter(x=>x.url==='/api/estop').length;
  let prevented=false;e.doc.emit('keydown',{key:'Escape',preventDefault(){prevented=true;}});await flush();
  assert(prevented);assert.equal(e.calls.filter(x=>x.url==='/api/estop').length,beforeEscape+1);
  assert(e.el('unloadFeedback').textContent.includes('未连接'));
  tests.push('disconnect clears live readback; Escape remains available and reports unconfirmed offline release');

  assert(e.calls.filter(x=>x.init.method==='POST').every(x=>x.init.headers['X-SO101-Token']==='test-csrf-token' && x.body.client_id==='fixture-client'));
  tests.push('all mutations carry automatic CSRF token and per-tab owner; no user login required');
  const report={environment:'Node.js VM + minimal DOM/API fixture; not a real browser or serial bus',passed:tests,count:tests.length};
  console.log(JSON.stringify(report,null,2));
})().catch(error=>{console.error(error);process.exitCode=1;});
