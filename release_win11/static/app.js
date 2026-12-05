"use strict";

(() => {
  const JOINTS = [
    ["shoulder_pan", "底座"], ["shoulder_lift", "肩关节"],
    ["elbow_flex", "肘关节"], ["wrist_flex", "腕俯仰"],
    ["wrist_roll", "腕旋转"], ["gripper", "夹爪电机"],
  ];
  const $ = (id) => document.getElementById(id);
  const state = {
    csrf: "", server: {}, online: false, polling: false, busy: false,
    motionBlocked: true, heartbeatPending: false, emergencyPending: false,
    armPending: false, safetyGeneration: 0, mutationVersion: 0,
    lastGoodPoll: 0, clientId: "", ports: [], recordings: [],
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

  function buildJoints() {
    JOINTS.forEach(([name, label], index) => {
      const card = document.createElement("article");
      card.className = "joint-card";
      // Only fixed labels are interpolated here. All device and user data use textContent below.
      card.innerHTML = `<div class="joint-title"><h3>${label}</h3><span id="joint-meta-${index}" class="joint-meta">ID — · 型号 —</span></div>
        <div class="joint-readout"><span id="joint-deg-${index}" class="degrees">—</span><span id="joint-raw-${index}" class="raw">raw —</span></div>
        <div id="joint-torque-${index}" class="torque">力矩状态未知</div>
        <dl class="joint-fields"><div><dt>Homing Offset</dt><dd id="joint-offset-${index}">—</dd></div><div><dt>EEPROM 限位</dt><dd id="joint-range-${index}">—</dd></div><div><dt>模式</dt><dd id="joint-mode-${index}">—</dd></div><div><dt>软件限位</dt><dd id="joint-soft-${index}">未确认</dd></div></dl>
        <div class="jog-row"><button type="button" class="secondary jog" data-joint="${index}" data-delta="-1" disabled>−1°</button><span>电机轴小步</span><button type="button" class="secondary jog" data-joint="${index}" data-delta="1" disabled>+1°</button></div>`;
      $("jointCards").append(card);
      const field = document.createElement("label");
      field.textContent = label;
      const input = document.createElement("input");
      input.type = "number"; input.min = "0"; input.max = "4095"; input.step = "1";
      input.id = "target-" + index; input.placeholder = "raw"; input.name = name;
      field.append(input); $("targetInputs").append(field);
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
    $("connectionBadge").textContent = state.online ? (connected ? "已连接 " + (s.port || "") : "未连接") : "服务未连接";
    $("connectionBadge").className = "badge" + (connected ? " good" : "");
    $("motionBadge").textContent = !state.online ? "动作状态未确认" : s.estop_latched ? "紧急卸力锁存" : s.armed ? (s.busy ? "动作执行中" : "动作已使能") : "只读 / 未使能";
    $("motionBadge").className = "badge" + (s.estop_latched ? " danger" : s.armed ? " active" : "");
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
      $("motionSettings").textContent = `限速 ${settings.max_velocity_deg_s}°/s · 限加速度 ${settings.max_acceleration_deg_s2}°/s² · 首次缓入至少 ${settings.soft_start_s || 3} 秒。回放按限制重新定时，不保证原录制速度。`;
    }
    const softJoints = s.limits && Array.isArray(s.limits.joints) ? s.limits.joints : [];
    JOINTS.forEach(([name], index) => {
      const m = connected ? motorAt(index) : null;
      $("joint-meta-" + index).textContent = m ? `ID ${m.id} · 型号 ${m.model}` : "ID — · 型号 —";
      $("joint-raw-" + index).textContent = "raw " + (m && Number.isFinite(m.raw) ? m.raw : "—");
      const deg = m && Number.isFinite(m.encoder_deg) ? m.encoder_deg : m && Number.isFinite(m.raw) ? m.raw * 360 / 4096 : null;
      $("joint-deg-" + index).textContent = deg === null ? "—" : deg.toFixed(2) + "°";
      const torque = m ? m.torque_enabled : null;
      $("joint-torque-" + index).textContent = torque === 0 || torque === false ? "力矩关闭（读回）" : torque === 1 || torque === true ? "力矩开启（读回）" : "力矩状态未知";
      $("joint-torque-" + index).className = "torque" + (torque === 1 || torque === true ? " on" : torque === 0 || torque === false ? " off" : "");
      $("joint-offset-" + index).textContent = m && m.homing_offset !== undefined ? String(m.homing_offset) : "—";
      $("joint-range-" + index).textContent = m && m.min_angle_limit !== undefined ? `${m.min_angle_limit} … ${m.max_angle_limit}` : "—";
      $("joint-mode-" + index).textContent = m && m.operating_mode !== undefined ? (m.operating_mode === 0 ? "位置模式 (0)" : "模式 " + m.operating_mode) : "—";
      const soft = softJoints.find((j) => j.name === name) || softJoints[index];
      $("joint-soft-" + index).textContent = soft ? `${soft.min} … ${soft.max}` : "未确认";
      const input = $("target-" + index);
      input.disabled = !active || !!play.active || !!play.paused || !!rec.active;
    });
    document.querySelectorAll(".jog").forEach((b) => { b.disabled = !active || !!play.active || !!play.paused || !!rec.active; });
    $("fillTargetsBtn").disabled = !connected;
    $("targetBtn").disabled = !active || !!play.active || !!play.paused || !!rec.active;
    const allTorquesOff = connected && (s.motors || []).length === 6 && s.motors.every((m) => m.torque_enabled === 0 || m.torque_enabled === false);
    $("recordStartBtn").disabled = !connected || !!s.armed || !!rec.active || !!play.active || !!play.paused || state.busy || !allTorquesOff;
    $("recordStopBtn").disabled = !connected || !rec.active || state.busy;
    $("recordName").disabled = !!rec.active;
    $("recordStatus").textContent = rec.active ? `录制中 · ${rec.samples || rec.frame_count || 0} 帧` : "未录制";
    $("recordStatus").className = "badge" + (rec.active ? " active" : "");
    $("playBtn").disabled = !active || !!rec.active || !!play.active || !!play.paused || !$("recordingSelect").value;
    $("pauseBtn").disabled = !connected || !play.active || !!play.paused || state.busy;
    $("resumeBtn").disabled = !active || !play.paused;
    $("stopBtn").disabled = !connected || (!play.active && !play.paused && !s.armed) || state.busy;
    $("recordingSelect").disabled = !!play.active || !!play.paused;
    $("playbackStatus").textContent = play.paused ? "回放已暂停并卸力。确认现场后重新启用动作，再继续回放；从实时位置缓入，不追赶原时钟。" : play.active ? `正在回放 ${play.name || ""} · ${play.index || 0} / ${play.total || "—"}。` : "没有待执行动作。回放一次后结束，不自动循环。";
    if (connected) $("readTimestamp").textContent = "最近读回 " + (s.sample_time || s.updated_at || new Date(state.lastGoodPoll).toLocaleTimeString("zh-CN", {hour12:false})) + (Number.isFinite(s.feedback_age_s) ? ` · 数据龄 ${s.feedback_age_s.toFixed(1)} 秒` : "");
    else $("readTimestamp").textContent = "没有可确认的实时硬件读数";
    $("unloadFeedback").hidden = s.last_unload_verified === null || s.last_unload_verified === undefined || !!s.armed;
    $("unloadFeedback").className = "alert " + (s.last_unload_verified === true && connected ? "good" : "warning");
    $("unloadFeedback").textContent = s.last_unload_verified === true ? (connected ? "最近一次卸力已逐轴回读确认：六轴力矩均为 0。请继续支撑机械臂。" : "上次卸力曾逐轴回读确认，但当前未连接，无法确认实时力矩状态。") : s.last_unload_error || "尚未确认六轴全部卸力；请在现场核对状态，必要时直接断电。";
    if (state.online && s.error) showError(String(s.error));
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
  $("disconnectBtn").addEventListener("click", () => { state.motionBlocked = true; void action("/api/disconnect", {}, "已请求断开连接"); });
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
  $("disarmBtn").addEventListener("click", () => { state.motionBlocked = true; $("armConfirm").checked = false; void action("/api/disarm", {}, "已请求退出动作并卸力"); });
  $("estopBtn").addEventListener("click", () => void emergency());
  $("resetEstopBtn").addEventListener("click", () => action("/api/reset-estop", {}, "已请求解除锁存，保持未使能"));
  $("fillTargetsBtn").addEventListener("click", () => {
    JOINTS.forEach((_, index) => { const m = motorAt(index); if (m && Number.isFinite(m.raw)) $("target-" + index).value = String(m.raw); });
  });
  $("targetBtn").addEventListener("click", () => {
    const raw = JOINTS.map((_, index) => $("target-" + index).value.trim());
    if (raw.some((v) => !/^\d+$/.test(v))) { log("请填写六个完整的 raw 整数目标。", true); return; }
    const positions = raw.map(Number);
    if (positions.some((v) => v < 0 || v > 4095)) { log("raw 目标应在 0～4095 内，且满足各轴软件限位。", true); return; }
    void action("/api/target", {positions}, "已提交软启动目标");
  });
  $("recordStartBtn").addEventListener("click", () => action("/api/record/start", {name:$("recordName").value.trim()}, "开始只读录制"));
  $("recordStopBtn").addEventListener("click", async () => { const result = await action("/api/record/stop", {}, "已结束并保存录制"); if (result) await recordings(); });
  $("recordingsBtn").addEventListener("click", recordings);
  $("recordingSelect").addEventListener("change", render);
  $("playBtn").addEventListener("click", () => action("/api/play", {recording_id:$("recordingSelect").value}, "开始单次回放"));
  $("pauseBtn").addEventListener("click", () => { state.motionBlocked = true; $("armConfirm").checked = false; void action("/api/pause", {}, "回放暂停并卸力；继续前需重新启用动作"); });
  $("resumeBtn").addEventListener("click", () => action("/api/resume", {}, "从当前实时位置缓入并继续回放"));
  $("stopBtn").addEventListener("click", () => { state.motionBlocked = true; $("armConfirm").checked = false; void action("/api/stop", {}, "停止回放并卸力"); });
  $("clearEventsBtn").addEventListener("click", () => $("eventLog").replaceChildren());
  window.addEventListener("blur", () => loseForeground("控制页离开前台"));
  document.addEventListener("visibilitychange", () => { if (document.hidden) loseForeground("控制页已隐藏"); });
  window.addEventListener("pagehide", () => loseForeground("控制页正在关闭"));
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") { event.preventDefault(); void emergency("按下 Esc"); } });
  void poll().then(() => Promise.all([ports(), recordings()]));
  setInterval(poll, 500);
  setInterval(heartbeat, 250);
})();
