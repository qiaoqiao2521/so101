"use strict";

(() => {
  const JOINTS = [
    ["shoulder_pan", "底座"], ["shoulder_lift", "肩关节"],
    ["elbow_flex", "肘关节"], ["wrist_flex", "腕俯仰"],
    ["wrist_roll", "腕旋转"], ["gripper", "夹爪电机"],
  ];
  const VIEW_BUTTONS = [["viewIsoBtn", "iso"], ["viewFrontBtn", "front"], ["viewSideBtn", "side"], ["viewTopBtn", "top"]];
  const LAYOUT_BUTTONS = [["layoutSideBySideBtn", "side_by_side"], ["layoutOverlayBtn", "overlay"]];
  const $ = (id) => document.getElementById(id);
  const state = {
    csrf: "", server: {}, online: false, polling: false, busy: false,
    motionBlocked: true, heartbeatPending: false, emergencyPending: false,
    armPending: false, safetyGeneration: 0, mutationVersion: 0,
    lastGoodPoll: 0, clientId: "", ports: [], recordings: [],
    presetSignature: "", ghostVisible: true, ghostLabel: "未设置",
    sourceMode: "auto", layoutMode: "side_by_side", viewName: "iso", followPending: false, followStopQueued: false,
    previewActive: false, viewerErrorLogged: false,
  };
  try {
    state.clientId = sessionStorage.getItem("so101-client-id") || crypto.randomUUID();
    sessionStorage.setItem("so101-client-id", state.clientId);
  } catch (_) {
    state.clientId = "page-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
  }

  function log(message, error = false) {
    const item = document.createElement("li");
    const stamp = document.createElement("time");
    stamp.textContent = new Date().toLocaleTimeString("zh-CN", {hour12:false});
    item.append(stamp, document.createTextNode(String(message)));
    if (error) item.className = "error";
    $("eventLog").prepend(item);
    while ($("eventLog").children.length > 40) $("eventLog").lastElementChild.remove();
  }

  function showError(message) {
    $("connectionError").hidden = !message;
    $("connectionError").textContent = message || "";
  }

  async function request(path, body, options = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), options.timeout || 6000);
    const headers = {};
    const init = {method:body === undefined ? "GET" : "POST", headers,
      credentials:"same-origin", cache:"no-store", signal:controller.signal};
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      headers["X-SO101-Token"] = state.csrf;
      init.body = JSON.stringify({...body, client_id:state.clientId});
    }
    if (options.keepalive) init.keepalive = true;
    try {
      const response = await fetch(path, init);
      let result;
      try { result = await response.json(); }
      catch (_) { throw new Error("服务没有返回有效状态，请检查控制台窗口。"); }
      if (!response.ok || result.ok === false) {
        throw new Error(typeof result.error === "string" ? result.error : result.message || "操作未完成（" + response.status + "）");
      }
      return result;
    } finally { clearTimeout(timeout); }
  }

  function recordingState() {
    const value = state.server.recording;
    return value && typeof value === "object" ? value : {active:!!value};
  }
  function playbackState() {
    const value = state.server.playback;
    return value && typeof value === "object" ? value : {active:!!value};
  }
  function motorAt(index) {
    const motors = state.server.motors || [];
    return motors.find((m) => m.name === JOINTS[index][0]) || motors[index] || null;
  }
  function limitsState() {
    const limits = state.server.limits || {};
    const ready = state.server.motion_ready !== undefined ? !!state.server.motion_ready : !!limits.ready;
    return {ready, reason:state.server.motion_block_reason || limits.reason || "请配置并确认六轴软件限位；原始 EEPROM 全行程不能直接当作机械安全范围。"};
  }
  function softLimits() {
    const limits = state.server.limits;
    return limits && Array.isArray(limits.joints) ? limits.joints : [];
  }
  function leaderState() {
    const value = state.server.leader;
    return value && typeof value === "object" ? value : {};
  }
  function teleopState() {
    const value = state.server.teleop;
    return value && typeof value === "object" ? value : {};
  }
  function presetList() {
    const value = state.server.presets;
    return Array.isArray(value) ? value : [];
  }
  function mayMove() {
    return state.online && state.server.connected && state.server.armed && !state.server.estop_latched &&
      !state.motionBlocked && !document.hidden && document.hasFocus() && !state.busy && !state.server.busy;
  }
  function acceptState(server) {
    state.server = server;
    state.online = true;
    state.lastGoodPoll = Date.now();
    if (!server.armed || server.estop_latched) state.motionBlocked = true;
    if (!server.error) showError("");
  }

  // ---------------------------------------------------------------- 3D 视口（可选依赖）

  function viewer() {
    return typeof window !== "undefined" && window.SO101Viewer ? window.SO101Viewer : null;
  }
  function callViewer(name, ...args) {
    const api = viewer();
    if (!api || typeof api[name] !== "function") return;
    try { api[name](...args); }
    catch (error) {
      if (!state.viewerErrorLogged) {
        state.viewerErrorLogged = true;
        log("3D 视口调用失败：" + (error && error.message ? error.message : String(error)), true);
      }
    }
  }
  function liveRaw6() {
    if (!(state.online && state.server.connected)) return null;
    const values = JOINTS.map((_, index) => { const m = motorAt(index); return m && Number.isFinite(m.raw) ? m.raw : null; });
    return values.every((v) => v !== null) ? values : null;
  }
  function leaderRaw6() {
    const leader = leaderState();
    if (!leader.connected) return null;
    const motors = Array.isArray(leader.motors) ? leader.motors : [];
    const values = JOINTS.map(([name], index) => {
      const m = motors.find((x) => x && x.name === name) || motors[index];
      return m && Number.isFinite(m.raw) ? m.raw : null;
    });
    return values.every((v) => v !== null) ? values : null;
  }
  function targetRaw6() {
    const values = JOINTS.map((_, index) => {
      const raw = String($("target-" + index).value || "").trim();
      return /^\d+$/.test(raw) ? Number(raw) : null;
    });
    return values.every((v) => v !== null) ? values : null;
  }
  function syncViewer() {
    const limits = softLimits();
    const leader = leaderRaw6();
    const sourceLabel = !state.online
      ? "服务未连接（待机参考姿态）"
      : state.server.connected
        ? "12V 从臂编码器读回"
        : leader !== null
          ? "7.4V 主臂只读姿态"
          : "待机参考姿态（未连接硬件）";
    callViewer("setLivePose", liveRaw6(), limits, sourceLabel);
    callViewer("setLeaderPose", leader, limits, leader !== null);
    if (!state.previewActive) {
      const target = targetRaw6();
      callViewer("setGhostPose", target, limits, state.ghostVisible && target !== null, state.ghostLabel);
    }
    callViewer("setSourceMode", state.sourceMode);
    callViewer("setLayoutMode", state.layoutMode);
  }

  // ---------------------------------------------------------------- 滑块与目标联动

  function softLimitAt(index) {
    const joints = softLimits();
    const name = JOINTS[index][0];
    const row = joints.find((j) => j && j.name === name) || joints[index];
    if (!row) return null;
    const low = Number(row.min !== undefined ? row.min : row.range_min);
    const high = Number(row.max !== undefined ? row.max : row.range_max);
    if (!Number.isFinite(low) || !Number.isFinite(high) || low >= high) return null;
    return {low, high};
  }
  function sliderBounds(index) {
    const limit = softLimitAt(index);
    return limit ? [limit.low, limit.high] : [0, 4095];
  }
  function setSliderValue(index, value) {
    const slider = $("slider-" + index);
    if (!slider) return;
    const bounds = sliderBounds(index);
    const numeric = Number(value);
    const clamped = Number.isFinite(numeric) ? Math.min(bounds[1], Math.max(bounds[0], Math.round(numeric))) : bounds[0];
    slider.value = String(clamped);
    const label = $("slider-value-" + index);
    if (label) label.textContent = String(clamped);
  }
  function applySliderBounds() {
    JOINTS.forEach((_, index) => {
      const slider = $("slider-" + index);
      if (!slider) return;
      const bounds = sliderBounds(index);
      slider.min = String(bounds[0]);
      slider.max = String(bounds[1]);
      setSliderValue(index, slider.value);
    });
  }
  // 虚影需要完整六轴姿态：未填写的目标轴用当前读回补齐，没有读回时用滑块当前值。
  function ensureTargetsFilled() {
    JOINTS.forEach((_, index) => {
      const input = $("target-" + index);
      if (/^\d+$/.test(String(input.value || "").trim())) return;
      const motor = motorAt(index);
      const slider = $("slider-" + index);
      const fallback = motor && Number.isFinite(motor.raw) ? motor.raw : Number(slider ? slider.value : 2048);
      input.value = String(Math.round(Number.isFinite(fallback) ? fallback : 2048));
    });
  }
  function onSliderInput(index) {
    const slider = $("slider-" + index);
    const raw = String(slider.value || "").trim();
    if (!/^\d+$/.test(raw)) return;
    $("target-" + index).value = raw;
    setSliderValue(index, Number(raw));
    ensureTargetsFilled();
    state.ghostLabel = "滑块目标";
    render();
  }
  function onTargetInput(index) {
    const raw = String($("target-" + index).value || "").trim();
    if (/^\d+$/.test(raw)) {
      setSliderValue(index, Number(raw));
      ensureTargetsFilled();
      state.ghostLabel = "输入框目标";
    }
    render();
  }

  // ---------------------------------------------------------------- 预设点位

  function presetById(id) {
    return presetList().find((p) => p && String(p.id) === String(id)) || null;
  }
  function presetSignature() {
    return presetList().map((p) => [p.id, p.name, Array.isArray(p.raw) ? p.raw.join(",") : ""].join("|")).join(";");
  }
  function rebuildPresets() {
    const signature = presetSignature();
    if (signature === state.presetSignature) return;
    state.presetSignature = signature;
    const buttons = $("presetButtons");
    buttons.replaceChildren();
    const select = $("presetSelect");
    const old = select.value;
    select.replaceChildren(new Option(presetList().length ? "选择预设" : "尚无预设", ""));
    presetList().forEach((preset) => {
      const id = String(preset.id || "");
      const name = String(preset.name || id);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary small-button";
      button.textContent = preset.builtin ? name : name + " · 自定义";
      button.dataset.presetId = id;
      button.addEventListener("click", () => applyPreset(id));
      buttons.append(button);
      select.append(new Option(name, id));
    });
    if ([...select.options].some((o) => o.value === old)) select.value = old;
  }
  function applyPreset(id) {
    const preset = presetById(id);
    if (!preset) { log("未找到该预设。", true); return; }
    const raw = Array.isArray(preset.raw) ? preset.raw : null;
    if (!raw || raw.length !== 6 || raw.some((v) => !Number.isFinite(Number(v)))) {
      log("预设数据不完整，无法填入。", true);
      return;
    }
    raw.forEach((value, index) => {
      $("target-" + index).value = String(Math.round(Number(value)));
      setSliderValue(index, Number(value));
    });
    $("presetSelect").value = String(id);
    state.ghostLabel = "预设 " + String(preset.name || id);
    log("已填入预设：" + String(preset.name || id) + "（只更新目标与虚影，未发送动作指令）");
    render();
  }

  // ---------------------------------------------------------------- 主从跟随

  function teleopClampedLabels(teleop) {
    if (Array.isArray(teleop.clamped_joint_names)) {
      return teleop.clamped_joint_names.map((name) => {
        const entry = JOINTS.find(([key]) => key === name);
        return entry ? entry[1] : String(name);
      });
    }
    const clamped = Array.isArray(teleop.clamped_joints) ? teleop.clamped_joints : [];
    if (clamped.length !== JOINTS.length) return [];
    const names = [];
    JOINTS.forEach(([, label], index) => {
      const value = Number(clamped[index]);
      const limit = softLimitAt(index);
      if (limit && Number.isFinite(value) && (value <= limit.low || value >= limit.high)) {
        names.push(label);
      }
    });
    return names;
  }
  function followGate() {
    const teleop = teleopState();
    const leader = leaderState();
    return {
      ready: !!teleop.ready && !!leader.connected && !state.server.estop_latched,
      enabled: !!teleop.follow_enabled,
      reason: teleop.block_reason || "请先挂载 7.4V 只读主臂并使能 12V 从臂",
    };
  }
  async function setFollow(enabled, reason) {
    const toggle = $("teleopFollowToggle");
    if (!toggle) return;
    if (!enabled && !toggle.checked && !teleopState().follow_enabled) return;
    toggle.checked = !!enabled;
    if (state.followPending) {
      // 跟随请求在途时不能直接丢弃停止请求，否则服务端可能仍处于跟随状态。
      if (!enabled) state.followStopQueued = true;
      return;
    }
    state.followPending = true;
    try {
      // 跟随开关不排队：急停、失焦与卸力时必须立刻把关闭请求发出去。
      const result = await request("/api/teleop/follow", {enabled: !!enabled});
      state.mutationVersion += 1;
      if (result.state) acceptState(result.state);
      log(enabled ? "已开启主从安全跟随。" : "已停止主从跟随（" + (reason || "手动") + "）。");
    } catch (error) {
      toggle.checked = false;
      log(error.message, true);
      showError(error.message);
    } finally {
      state.followPending = false;
      const queued = state.followStopQueued;
      state.followStopQueued = false;
      render();
      if (queued) void setFollow(false, "排队停止");
    }
  }
  function stopFollow(reason) {
    const toggle = $("teleopFollowToggle");
    if (!toggle || !toggle.checked) return;
    void setFollow(false, reason);
  }

  // ---------------------------------------------------------------- 读回卡片

  function buildJoints() {
    JOINTS.forEach(([name, label], index) => {
      const card = document.createElement("article");
      card.className = "joint-card";
      // Only fixed labels are interpolated here. All device and user data use textContent below.
      card.innerHTML = '<div class="joint-title"><h3>' + label + '</h3><span id="joint-meta-' + index + '" class="joint-meta">ID — · 型号 —</span></div>' +
        '<div class="joint-readout"><span id="joint-deg-' + index + '" class="degrees">—</span><span id="joint-raw-' + index + '" class="raw">raw —</span></div>' +
        '<div id="joint-torque-' + index + '" class="torque">力矩状态未知</div>' +
        '<dl class="joint-fields"><div><dt>Homing Offset</dt><dd id="joint-offset-' + index + '">—</dd></div><div><dt>EEPROM 限位</dt><dd id="joint-range-' + index + '">—</dd></div><div><dt>模式</dt><dd id="joint-mode-' + index + '">—</dd></div><div><dt>软件限位</dt><dd id="joint-soft-' + index + '">未确认</dd></div></dl>' +
        '<div id="joint-leader-' + index + '" class="leader-readout" hidden>主臂只读 raw —</div>' +
        '<div class="jog-row"><button type="button" class="secondary jog" data-joint="' + index + '" data-delta="-1" disabled>−1°</button><span>电机轴小步</span><button type="button" class="secondary jog" data-joint="' + index + '" data-delta="1" disabled>+1°</button></div>';
      $("jointCards").append(card);
      const field = document.createElement("label");
      field.textContent = label;
      const input = document.createElement("input");
      input.type = "number"; input.min = "0"; input.max = "4095"; input.step = "1";
      input.id = "target-" + index; input.placeholder = "raw"; input.name = name;
      field.append(input); $("targetInputs").append(field);
      input.addEventListener("input", () => onTargetInput(index));
      const slider = $("slider-" + index);
      if (slider) slider.addEventListener("input", () => onSliderInput(index));
    });
    document.querySelectorAll(".jog").forEach((button) => {
      button.addEventListener("click", () => action("/api/jog", {joint:Number(button.dataset.joint),delta_deg:Number(button.dataset.delta)}, "已提交小幅移动"));
    });
  }

  function render() {
    const s = state.server;
    const connected = state.online && !!s.connected;
    const rec = recordingState();
    const play = playbackState();
    const limits = limitsState();
    const active = mayMove();
    const leader = leaderState();
    const teleop = teleopState();
    const gate = followGate();
    const leaderMotors = Array.isArray(leader.motors) ? leader.motors : [];
    $("connectionBadge").textContent = state.online ? (connected ? "已连接 " + (s.port || "") : "未连接") : "服务未连接";
    $("connectionBadge").className = "badge" + (connected ? " good" : "");
    $("leaderBadge").textContent = leader.connected ? "主臂只读 " + (leader.port || "") : "主臂未挂载";
    $("leaderBadge").className = "badge" + (leader.connected ? " good" : "");
    $("motionBadge").textContent = !state.online ? "动作状态未确认" : s.estop_latched ? "紧急卸力锁存" : s.armed ? (s.busy ? "动作执行中" : "动作已使能") : "只读 / 未使能";
    $("motionBadge").className = "badge" + (s.estop_latched ? " danger" : s.armed ? " active" : "");
    $("followBadge").textContent = teleop.follow_enabled ? "跟随中" : "跟随关闭";
    $("followBadge").className = "badge" + (teleop.follow_enabled ? " active" : "");
    $("estopNotice").hidden = !s.estop_latched;
    $("resetEstopBtn").disabled = !state.online || state.busy || !!s.armed;
    $("connectBtn").disabled = !state.online || connected || state.busy;
    $("disconnectBtn").disabled = !connected || state.busy;
    $("snapshotBtn").disabled = !connected || state.busy || !!s.armed;
    $("portsBtn").disabled = state.busy;
    $("portSelect").disabled = connected || state.busy;
    $("armBtn").disabled = !connected || !!s.armed || !!s.estop_latched || !limits.ready || !$("armConfirm").checked || state.busy || !!rec.active;
    $("disarmBtn").disabled = !connected || !s.armed || state.busy;
    $("limitsNotice").textContent = limits.ready ? "六轴软件限位已载入。启用动作前仍请确认当前姿态与现场活动空间。" : limits.reason;
    $("limitsNotice").className = "alert " + (limits.ready ? "good" : "warning");
    const settings = s.settings || {};
    if (Number.isFinite(settings.max_velocity_deg_s) && Number.isFinite(settings.max_acceleration_deg_s2)) {
      $("motionSettings").textContent = "限速 " + settings.max_velocity_deg_s + "°/s · 限加速度 " + settings.max_acceleration_deg_s2 + "°/s² · 首次缓入至少 " + (settings.soft_start_s || 3) + " 秒。回放按限制重新定时，不保证原录制速度。";
    }
    const softJoints = softLimits();
    JOINTS.forEach(([name], index) => {
      const m = connected ? motorAt(index) : null;
      $("joint-meta-" + index).textContent = m ? "ID " + m.id + " · 型号 " + m.model : "ID — · 型号 —";
      $("joint-raw-" + index).textContent = "raw " + (m && Number.isFinite(m.raw) ? m.raw : "—");
      const deg = m && Number.isFinite(m.encoder_deg) ? m.encoder_deg : m && Number.isFinite(m.raw) ? m.raw * 360 / 4096 : null;
      $("joint-deg-" + index).textContent = deg === null ? "—" : deg.toFixed(2) + "°";
      const torque = m ? m.torque_enabled : null;
      $("joint-torque-" + index).textContent = torque === 0 || torque === false ? "力矩关闭（读回）" : torque === 1 || torque === true ? "力矩开启（读回）" : "力矩状态未知";
      $("joint-torque-" + index).className = "torque" + (torque === 1 || torque === true ? " on" : torque === 0 || torque === false ? " off" : "");
      $("joint-offset-" + index).textContent = m && m.homing_offset !== undefined ? String(m.homing_offset) : "—";
      $("joint-range-" + index).textContent = m && m.min_angle_limit !== undefined ? m.min_angle_limit + " … " + m.max_angle_limit : "—";
      $("joint-mode-" + index).textContent = m && m.operating_mode !== undefined ? (m.operating_mode === 0 ? "位置模式 (0)" : "模式 " + m.operating_mode) : "—";
      const soft = softJoints.find((j) => j.name === name) || softJoints[index];
      $("joint-soft-" + index).textContent = soft ? soft.min + " … " + soft.max : "未确认";
      const leaderMotor = leader.connected ? (leaderMotors.find((x) => x && x.name === name) || leaderMotors[index]) : null;
      const leaderNode = $("joint-leader-" + index);
      leaderNode.hidden = !leaderMotor;
      leaderNode.textContent = leaderMotor && Number.isFinite(leaderMotor.raw) ? "主臂只读 raw " + leaderMotor.raw : "主臂只读 raw —";
      const input = $("target-" + index);
      input.disabled = !active || !!play.active || !!play.paused || !!rec.active;
    });
    document.querySelectorAll(".jog").forEach((b) => { b.disabled = !active || !!play.active || !!play.paused || !!rec.active; });
    $("fillTargetsBtn").disabled = !connected;
    $("targetBtn").disabled = !active || !!play.active || !!play.paused || !!rec.active;
    applySliderBounds();
    const allTorquesOff = connected && (s.motors || []).length === 6 && s.motors.every((m) => m.torque_enabled === 0 || m.torque_enabled === false);
    $("recordStartBtn").disabled = !connected || !!s.armed || !!rec.active || !!play.active || !!play.paused || state.busy || !allTorquesOff;
    $("recordStopBtn").disabled = !connected || !rec.active || state.busy;
    $("recordName").disabled = !!rec.active;
    $("recordStatus").textContent = rec.active ? "录制中 · " + (rec.samples || rec.frame_count || 0) + " 帧" : "未录制";
    $("recordStatus").className = "badge" + (rec.active ? " active" : "");
    $("playBtn").disabled = !active || !!rec.active || !!play.active || !!play.paused || !$("recordingSelect").value;
    $("pauseBtn").disabled = !connected || !play.active || !!play.paused || state.busy;
    $("resumeBtn").disabled = !active || !play.paused;
    $("stopBtn").disabled = !connected || (!play.active && !play.paused && !s.armed) || state.busy;
    $("recordingSelect").disabled = !!play.active || !!play.paused;
    $("playbackStatus").textContent = play.paused ? "回放已暂停并卸力。确认现场后重新启用动作，再继续回放；从实时位置缓入，不追赶原时钟。" : play.active ? "正在回放 " + (play.name || "") + " · " + (play.index || 0) + " / " + (play.total || "—") + "。" : "没有待执行动作。回放一次后结束，不自动循环。";
    $("previewRecordingBtn").disabled = !$("recordingSelect").value || !!play.active || !!play.paused || state.previewActive;
    $("stopPreviewBtn").disabled = !state.previewActive;

    // 主臂只读区
    $("leaderStatusBadge").textContent = leader.connected ? "只读已挂载 " + (leader.port || "") : (leader.error ? "挂载失败" : "未挂载");
    $("leaderStatusBadge").className = "badge" + (leader.connected ? " good" : leader.error ? " danger" : "");
    $("leaderConnectBtn").disabled = !state.online || !!leader.connected || state.busy;
    $("leaderDisconnectBtn").disabled = !state.online || !leader.connected || state.busy;
    $("leaderPortSelect").disabled = !!leader.connected || state.busy;
    const followToggle = $("teleopFollowToggle");
    if (!state.followPending && teleop.follow_enabled === false && followToggle.checked) followToggle.checked = false;
    followToggle.disabled = !(gate.ready || followToggle.checked);
    const clampedNames = teleop.follow_enabled ? teleopClampedLabels(teleop) : [];
    $("teleopStatusNotice").textContent = teleop.follow_enabled
      ? "跟随已开启：从臂按相对偏移跟随主臂，受软件限位与缓入限速约束；急停、失焦或卸力会自动停止。" +
        (clampedNames.length ? " · 软限位已钳制：" + clampedNames.join("、") : "")
      : (gate.ready ? "可以勾选跟随：开启瞬间锚定相对偏移，从臂不会跳变。" : gate.reason);

    // 预设点位
    rebuildPresets();
    const selectedPreset = presetById($("presetSelect").value);
    $("presetMoveBtn").disabled = !active || !!play.active || !!play.paused || !!rec.active || !selectedPreset;
    $("deletePresetBtn").disabled = !selectedPreset || !!selectedPreset.builtin || state.busy;
    $("savePresetBtn").disabled = !connected || state.busy;
    $("presetNameInput").disabled = !connected || state.busy;

    // 3D 视口控件
    VIEW_BUTTONS.forEach(([id, view]) => {
      $(id).className = "secondary small-button" + (state.viewName === view ? " active-view" : "");
    });
    LAYOUT_BUTTONS.forEach(([id, mode]) => {
      $(id).className = "secondary small-button" + (state.layoutMode === mode ? " active-view" : "");
    });
    const effectiveSource = state.sourceMode === "leader" && !leader.connected ? "auto" : state.sourceMode;
    // 默认并排模式在待机（未连接串口）时也同时展示主臂与从臂两台 SO-101；
    // 仅当用户主动选择叠合或 3D 显示源=12V 从臂时才回到单臂。
    const sideBySideActive = state.layoutMode === "side_by_side" && effectiveSource === "auto";
    const overlayDualActive = state.layoutMode === "overlay" && effectiveSource === "auto";
    $("layoutModeLabel").textContent = sideBySideActive
      ? "并排（左 7.4V 主臂 / 右 12V 从臂）"
      : overlayDualActive
        ? "叠合（同轴对比）"
        : "单臂居中";
    $("sourceSelect").value = state.sourceMode;
    $("ghostToggle").checked = state.ghostVisible;

    if (connected) $("readTimestamp").textContent = "最近读回 " + (s.sample_time || s.updated_at || new Date(state.lastGoodPoll).toLocaleTimeString("zh-CN", {hour12:false})) + (Number.isFinite(s.feedback_age_s) ? " · 数据龄 " + s.feedback_age_s.toFixed(1) + " 秒" : "");
    else $("readTimestamp").textContent = "没有可确认的实时硬件读数";
    $("unloadFeedback").hidden = s.last_unload_verified === null || s.last_unload_verified === undefined || !!s.armed;
    $("unloadFeedback").className = "alert " + (s.last_unload_verified === true && connected ? "good" : "warning");
    $("unloadFeedback").textContent = s.last_unload_verified === true ? (connected ? "最近一次卸力已逐轴回读确认：六轴力矩均为 0。请继续支撑机械臂。" : "上次卸力曾逐轴回读确认，但当前未连接，无法确认实时力矩状态。") : s.last_unload_error || "尚未确认六轴全部卸力；请在现场核对状态，必要时直接断电。";
    if (state.online && s.error) showError(String(s.error));
    syncViewer();
    // Emergency release is deliberately never disabled or hidden by normal request state.
  }

  async function poll() {
    if (state.polling) return;
    state.polling = true;
    const version = state.mutationVersion;
    try {
      const result = await request("/api/status", undefined, {timeout:2500});
      if (result.csrf_token) state.csrf = result.csrf_token;
      // A status request begun before a mutation must not replace that mutation's fresh reply.
      if (version === state.mutationVersion) acceptState(result.state || result);
    } catch (error) {
      const wasArmed = !!state.server.armed;
      state.online = false;
      state.motionBlocked = true;
      showError("服务通信中断，不能确认机械臂状态。动作心跳已停止；请查看服务端窗口和现场情况。");
      if (wasArmed) $("focusNotice").hidden = false;
    } finally { state.polling = false; render(); }
  }

  async function ports() {
    try {
      const result = await request("/api/ports");
      state.ports = result.ports || [];
      const old = $("portSelect").value;
      $("portSelect").replaceChildren(new Option("自动匹配已配置设备", "auto"));
      state.ports.forEach((p) => {
        const port = p.device || p.port || p.name;
        $("portSelect").append(new Option(port + (p.description ? " · " + p.description : ""), port));
      });
      if ([...$("portSelect").options].some((o) => o.value === old)) $("portSelect").value = old;
      $("portDetail").textContent = state.ports.length ? "已枚举 " + state.ports.length + " 个串口。请选择目标机械臂；枚举本身不发送查询。" : "未发现 COM 口。请检查设备管理器的 CH340 / FTDI 驱动、USB 线及接口。";
      const leaderOld = $("leaderPortSelect").value;
      $("leaderPortSelect").replaceChildren(new Option("选择主臂串口", ""));
      state.ports.forEach((p) => {
        const port = p.device || p.port || p.name;
        $("leaderPortSelect").append(new Option(port + (p.description ? " · " + p.description : ""), port));
      });
      if ([...$("leaderPortSelect").options].some((o) => o.value === leaderOld)) $("leaderPortSelect").value = leaderOld;
    } catch (error) { log(error.message, true); }
  }

  async function recordings() {
    try {
      const result = await request("/api/recordings");
      state.recordings = result.recordings || [];
      const old = $("recordingSelect").value;
      $("recordingSelect").replaceChildren(new Option(state.recordings.length ? "选择已保存动作" : "尚无录制", ""));
      state.recordings.forEach((r) => {
        const id = r.id || r.recording_id;
        const count = r.samples || r.frame_count;
        $("recordingSelect").append(new Option((r.name || id) + (count ? " · " + count + " 帧" : ""), id));
      });
      if ([...$("recordingSelect").options].some((o) => o.value === old)) $("recordingSelect").value = old;
      render();
    } catch (error) { log(error.message, true); }
  }

  async function action(path, body, message) {
    if (state.busy) return;
    state.busy = true; render();
    try {
      const result = await request(path, body);
      state.mutationVersion += 1;
      if (result.state) acceptState(result.state);
      if (message) log(message);
      if (result.message) log(result.message);
      await poll();
      return result;
    } catch (error) { log(error.message, true); showError(error.message); }
    finally { state.busy = false; render(); }
  }

  async function emergency(reason = "手动紧急卸力", keepalive = false) {
    state.safetyGeneration += 1;
    state.motionBlocked = true;
    $("armConfirm").checked = false;
    stopFollow("紧急卸力");
    render();
    if (state.emergencyPending) return;
    state.emergencyPending = true;
    log(reason + "：正在发送卸力请求。");
    try {
      // This path bypasses the normal mutation queue so a slow connect/play request cannot hide the button.
      if (!state.csrf) {
        const info = await request("/api/status", undefined, {timeout:1500});
        state.csrf = info.csrf_token || "";
      }
      const result = await request("/api/estop", {reason}, {keepalive,timeout:4000});
      state.mutationVersion += 1;
      if (result.state) acceptState(result.state);
      if (state.server.last_unload_verified === true) log("六轴卸力已逐轴回读确认，紧急停止已锁存。");
      else {
        const problem = state.server.last_unload_error || "未确认六轴均已卸力；请让现场人员核对状态并在必要时直接断电。";
        log(problem, true);
        showError(problem);
      }
      await poll();
    } catch (_) {
      showError("无法确认紧急卸力已送达。不要继续操作；请让现场人员确认状态并在必要时直接断电。");
      log("紧急卸力未得到确认。", true);
    } finally { state.emergencyPending = false; render(); }
  }

  function loseForeground(reason) {
    const needsStop = state.armPending || (!!state.server.armed && !state.motionBlocked);
    state.safetyGeneration += 1;
    state.motionBlocked = true;
    $("armConfirm").checked = false;
    stopFollow("页面失焦");
    if (needsStop) {
      $("focusNotice").hidden = false;
      void emergency(reason, true);
    }
    render();
  }

  async function heartbeat() {
    // A normal in-flight request disables duplicate buttons, not the safety heartbeat.
    if (!state.online || !state.server.connected || !state.server.armed || state.server.estop_latched ||
        state.motionBlocked || document.hidden || !document.hasFocus() || state.heartbeatPending) return;
    if (Date.now() - state.lastGoodPoll > 1500) {
      loseForeground("状态读回超时");
      return;
    }
    state.heartbeatPending = true;
    try { await request("/api/heartbeat", {}, {timeout:900}); }
    catch (_) { loseForeground("动作心跳失败"); }
    finally { state.heartbeatPending = false; }
  }

  buildJoints();
  $("portsBtn").addEventListener("click", ports);
  $("connectBtn").addEventListener("click", () => action("/api/connect", {port:$("portSelect").value}, "已请求只读连接"));
  $("disconnectBtn").addEventListener("click", () => { state.motionBlocked = true; stopFollow("从臂断开"); void action("/api/disconnect", {}, "已请求断开连接"); });
  $("snapshotBtn").addEventListener("click", async () => {
    const result = await action("/api/snapshot", {}, "已导出只读基准快照");
    if (result) $("snapshotResult").textContent = result.path || result.file || (result.snapshot && result.snapshot.path) || "快照已写入 data/snapshots，新文件不会覆盖已有文件。";
  });
  $("armConfirm").addEventListener("change", render);
  $("armBtn").addEventListener("click", async () => {
    if (!$("armConfirm").checked || document.hidden || !document.hasFocus()) return;
    const generation = state.safetyGeneration;
    state.armPending = true;
    const result = await action("/api/arm", {confirm:true}, "动作已请求使能");
    state.armPending = false;
    if (result && state.server.armed && generation === state.safetyGeneration && document.hasFocus() && !document.hidden) {
      state.motionBlocked = false;
      $("focusNotice").hidden = true;
      render();
      void heartbeat();
    } else if (result && state.server.armed) {
      void emergency("使能完成前页面失焦或已请求停止", true);
    }
  });
  $("disarmBtn").addEventListener("click", () => { state.motionBlocked = true; $("armConfirm").checked = false; stopFollow("退出动作并卸力"); void action("/api/disarm", {}, "已请求退出动作并卸力"); });
  $("estopBtn").addEventListener("click", () => void emergency());
  $("resetEstopBtn").addEventListener("click", () => action("/api/reset-estop", {}, "已请求解除锁存，保持未使能"));
  $("fillTargetsBtn").addEventListener("click", () => {
    JOINTS.forEach((_, index) => {
      const m = motorAt(index);
      if (m && Number.isFinite(m.raw)) { $("target-" + index).value = String(m.raw); setSliderValue(index, m.raw); }
    });
    state.ghostLabel = "当前读数";
    render();
  });
  $("targetBtn").addEventListener("click", () => {
    const raw = JOINTS.map((_, index) => $("target-" + index).value.trim());
    if (raw.some((v) => !/^\d+$/.test(v))) { log("请填写六个完整的 raw 整数目标。", true); return; }
    const positions = raw.map(Number);
    if (positions.some((v) => v < 0 || v > 4095)) { log("raw 目标应在 0～4095 内，且满足各轴软件限位。", true); return; }
    void action("/api/target", {positions}, "已提交软启动目标");
  });

  $("presetSelect").addEventListener("change", render);
  $("presetMoveBtn").addEventListener("click", () => {
    const preset = presetById($("presetSelect").value);
    if (!preset || !Array.isArray(preset.raw) || preset.raw.length !== 6) { log("请先选择一个预设。", true); return; }
    const positions = preset.raw.map((v) => Math.round(Number(v)));
    if (positions.some((v) => !Number.isFinite(v) || v < 0 || v > 4095)) { log("预设 raw 目标应在 0～4095 内。", true); return; }
    void action("/api/target", {positions}, "已提交预设软启动目标：" + String(preset.name || preset.id));
  });
  $("savePresetBtn").addEventListener("click", async () => {
    const name = $("presetNameInput").value.trim();
    if (!name) { log("请填写预设名称。", true); return; }
    const raw = liveRaw6();
    if (!raw) { log("没有可保存的六轴读数。", true); return; }
    const result = await action("/api/presets/save", {name, positions: raw.map((v) => Math.round(v))}, "已保存预设：" + name);
    if (result) { $("presetNameInput").value = ""; state.presetSignature = ""; render(); }
  });
  $("deletePresetBtn").addEventListener("click", async () => {
    const preset = presetById($("presetSelect").value);
    if (!preset) { log("请先选择一个预设。", true); return; }
    if (preset.builtin) { log("内置预设不可删除。", true); return; }
    const result = await action("/api/presets/delete", {preset_id: String(preset.id)}, "已删除预设：" + String(preset.name || preset.id));
    if (result) { state.presetSignature = ""; render(); }
  });

  $("leaderConnectBtn").addEventListener("click", () => {
    const port = $("leaderPortSelect").value;
    if (!port) { log("请选择 7.4V 主臂串口。", true); return; }
    void action("/api/leader/connect", {port}, "已请求只读挂载 7.4V 主臂");
  });
  $("leaderDisconnectBtn").addEventListener("click", () => {
    stopFollow("主臂断开");
    void action("/api/leader/disconnect", {}, "已请求断开 7.4V 主臂");
  });
  $("teleopFollowToggle").addEventListener("change", () => {
    const toggle = $("teleopFollowToggle");
    if (toggle.checked) {
      const gate = followGate();
      if (!gate.ready) { toggle.checked = false; log(gate.reason, true); render(); return; }
      void setFollow(true, "手动开启");
    } else {
      void setFollow(false, "手动关闭");
    }
  });

  VIEW_BUTTONS.forEach(([id, view]) => {
    $(id).addEventListener("click", () => { state.viewName = view; callViewer("setCameraView", view); render(); });
  });
  LAYOUT_BUTTONS.forEach(([id, mode]) => {
    $(id).addEventListener("click", () => { state.layoutMode = mode; callViewer("setLayoutMode", mode); render(); });
  });
  $("sourceSelect").addEventListener("change", () => { state.sourceMode = $("sourceSelect").value || "auto"; syncViewer(); render(); });
  $("ghostToggle").addEventListener("change", () => { state.ghostVisible = $("ghostToggle").checked; syncViewer(); render(); });

  $("recordStartBtn").addEventListener("click", () => action("/api/record/start", {name:$("recordName").value.trim()}, "开始只读录制"));
  $("recordStopBtn").addEventListener("click", async () => { const result = await action("/api/record/stop", {}, "已结束并保存录制"); if (result) await recordings(); });
  $("recordingsBtn").addEventListener("click", recordings);
  $("recordingSelect").addEventListener("change", render);
  $("playBtn").addEventListener("click", () => action("/api/play", {recording_id:$("recordingSelect").value}, "开始单次回放"));
  $("pauseBtn").addEventListener("click", () => { state.motionBlocked = true; $("armConfirm").checked = false; void action("/api/pause", {}, "回放暂停并卸力；继续前需重新启用动作"); });
  $("resumeBtn").addEventListener("click", () => action("/api/resume", {}, "从当前实时位置缓入并继续回放"));
  $("stopBtn").addEventListener("click", () => { state.motionBlocked = true; $("armConfirm").checked = false; void action("/api/stop", {}, "停止回放并卸力"); });
  $("previewRecordingBtn").addEventListener("click", async () => {
    const id = $("recordingSelect").value;
    if (!id) { log("请先选择一条已保存动作。", true); return; }
    const api = viewer();
    if (!api || typeof api.playPreviewFrames !== "function") {
      log("当前环境没有可用的 3D 视口，无法离线预览轨迹。", true);
      return;
    }
    try {
      const result = await request("/api/recordings/" + encodeURIComponent(id));
      const frames = result.frames || (result.recording && result.recording.frames) || [];
      if (!Array.isArray(frames) || !frames.length) { log("该动作没有可预览的轨迹帧。", true); return; }
      state.previewActive = true;
      $("previewStatus").textContent = "离线预览中 · 0 / " + frames.length + " 帧（不写串口）";
      api.playPreviewFrames(frames, softLimits(), (index, total) => {
        $("previewStatus").textContent = "离线预览中 · " + index + " / " + total + " 帧（不写串口）";
      }, () => {
        state.previewActive = false;
        $("previewStatus").textContent = "离线预览结束 · 共 " + frames.length + " 帧（未驱动机械臂）";
        render();
      });
      log("已开始离线 3D 轨迹预览，不写串口、不驱动机械臂。");
    } catch (error) {
      state.previewActive = false;
      log(error.message, true);
    }
    render();
  });
  $("stopPreviewBtn").addEventListener("click", () => {
    const api = viewer();
    if (api && typeof api.stopPreview === "function") { try { api.stopPreview(); } catch (_) { /* 预览停止失败不影响安全链路 */ } }
    state.previewActive = false;
    $("previewStatus").textContent = "已停止离线预览（未驱动机械臂）";
    render();
  });
  // ---------------------------------------------------------------- 顶部标签页
  // 桌面单屏下四个面板共用一个区域，只切换可见性，不改变任何控制语义或网络行为。
  const TAB_PANELS = {serial:"panelSerial", control:"panelControl", record:"panelRecord", log:"panelLog"};
  const TAB_BUTTONS = {serial:"tabSerialBtn", control:"tabControlBtn", record:"tabRecordBtn", log:"tabLogBtn"};
  function showTab(name) {
    const target = TAB_PANELS[name] ? name : "serial";
    Object.entries(TAB_PANELS).forEach(([key, id]) => {
      const panel = $(id);
      if (panel) panel.hidden = key !== target;
    });
    Object.entries(TAB_BUTTONS).forEach(([key, id]) => {
      const button = $(id);
      if (!button) return;
      const on = key === target;
      button.className = "tab-btn" + (on ? " active" : "");
      if (typeof button.setAttribute === "function") button.setAttribute("aria-selected", on ? "true" : "false");
    });
  }
  Object.entries(TAB_BUTTONS).forEach(([key, id]) => {
    const button = $(id);
    if (button) button.addEventListener("click", () => showTab(key));
  });
  showTab("serial");

  $("clearEventsBtn").addEventListener("click", () => $("eventLog").replaceChildren());
  window.addEventListener("blur", () => loseForeground("控制页离开前台"));
  document.addEventListener("visibilitychange", () => { if (document.hidden) loseForeground("控制页已隐藏"); });
  window.addEventListener("pagehide", () => loseForeground("控制页正在关闭"));
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); void emergency("按下 Esc"); } });
  void poll().then(() => Promise.all([ports(), recordings()]));
  setInterval(poll, 500);
  setInterval(heartbeat, 250);
})();
