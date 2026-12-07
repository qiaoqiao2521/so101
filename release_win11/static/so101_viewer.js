// SO-101 本地化 WebGL 3D 数字孪生引擎（Track B）。
//
// 约束：
//   * 只从本地 /static/vendor 与 /static/meshes 取资源，零外网 CDN，零构建步骤。
//   * 原生 ES Module；本文件由 /static/so101_viewer.js 提供，因此 ./vendor/* 解析到 /static/vendor/*。
//   * 运动学树逐值抄自 workspaces/so101_ws/src/so101_mujoco/models/so101.xml（Z-up，米制）。
//   * 本模块只读编码器 raw 计数并做 3D 预览，不写串口、不发任何网络请求。
//
// 姿态来源如实说明：后端 raw 是单圈编码器计数（4096 计数/圈），不是 URDF 机械零位。
// 这里的 raw -> 关节弧度映射是“编码器中位 2048 对应关节偏移”的估计，仅用于 3D 预览。

import * as THREE from "./vendor/three.module.js";
import { OrbitControls } from "./vendor/OrbitControls.js";

const JOINT_ORDER = ["shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper"];
const COUNTS_PER_REV = 4096;
const RAW_CENTER = 2048;
const TWO_PI = Math.PI * 2;

// 按 so101.xml 运动学核验的关节方向符号与零位偏移（raw=2048 对应 SO-101 标准 L 姿）。
const JOINT_SIGN = {shoulder_pan: -1, shoulder_lift: 1, elbow_flex: 1, wrist_flex: 1, wrist_roll: 1, gripper: 1};
const JOINT_OFFSET_RAD = {shoulder_pan: 0, shoulder_lift: 0, elbow_flex: 0, wrist_flex: 0, wrist_roll: 0, gripper: 0.55};
// 待机参考姿态：从臂保持标准中位，主臂用轻微不同姿态，让并排待机时两台一眼可辨。
const STANDBY_RAW = [2048, 2048, 2048, 2048, 2048, 2048];
const STANDBY_LEADER_RAW = [2048, 1880, 2620, 2160, 2010, 2300];
// so101.xml 中各 hinge 的 range，仅用于防止网格自穿插的显示钳制。
const JOINT_RANGE_RAD = {
  shoulder_pan: [-1.9198621771937616, 1.9198621771937634],
  shoulder_lift: [-1.7453292519943224, 1.7453292519943366],
  elbow_flex: [-1.69, 1.69],
  wrist_flex: [-1.6580628494556928, 1.6580627293335335],
  wrist_roll: [-2.7438472969992493, 2.841206309382605],
  gripper: [-0.17453297762778586, 1.7453291995659765],
};

// 逐连杆 pos / quat（MuJoCo 顺序 w,x,y,z）与视觉 geom，全部取自 so101.xml。
const LINKS = [
  {
    name: "base", pos: [0, 0, 0], quat: [1, 0, 0, 0], joint: null,
    geoms: [
      {mesh: "base_motor_holder_so101_v1", pos: [-0.00636471, -9.94414e-05, -0.0024], quat: [0.5, 0.5, 0.5, 0.5]},
      {mesh: "base_so101_v2", pos: [-0.00636471, -8.97657e-09, -0.0024], quat: [0.5, 0.5, 0.5, 0.5]},
      {mesh: "sts3215_03a_v1", pos: [0.0263353, -8.97657e-09, 0.0437], quat: [1, -2.85511e-16, -9.64433e-17, 6.12908e-16]},
      {mesh: "waveshare_mounting_plate_so101_v2", pos: [-0.0309827, -0.000199441, 0.0474], quat: [0.5, 0.5, 0.5, 0.5]},
    ],
    sites: [],
  },
  {
    name: "shoulder", pos: [0.0388353, -8.97657e-09, 0.0624], quat: [3.56167e-16, 1.22818e-15, -1, -4.14635e-16], joint: "shoulder_pan",
    geoms: [
      {mesh: "sts3215_03a_v1", pos: [-0.0303992, 0.000422241, -0.0417], quat: [0.5, 0.5, 0.5, -0.5]},
      {mesh: "motor_holder_so101_base_v1", pos: [-0.0675992, -0.000177759, 0.0158499], quat: [0.5, 0.5, -0.5, 0.5]},
      {mesh: "rotation_pitch_so101_v1", pos: [0.0122008, 2.22413e-05, 0.0464], quat: [0.707107, -0.707107, -0, 8.3163e-34]},
    ],
    sites: [],
  },
  {
    name: "upper_arm", pos: [-0.0303992, -0.0182778, -0.0542], quat: [0.5, -0.5, -0.5, -0.5], joint: "shoulder_lift",
    geoms: [
      {mesh: "sts3215_03a_v1", pos: [-0.11257, -0.0155, 0.0187], quat: [4.56308e-16, -0.707107, 0.707107, -1.37383e-16]},
      {mesh: "upper_arm_so101_v1", pos: [-0.065085, 0.012, 0.0182], quat: [0, 1, 0, 0]},
    ],
    sites: [],
  },
  {
    name: "lower_arm", pos: [-0.11257, -0.028, 1.73763e-16], quat: [0.707107, -5.98613e-17, -2.58051e-17, 0.707107], joint: "elbow_flex",
    geoms: [
      {mesh: "under_arm_so101_v1", pos: [-0.0648499, -0.032, 0.0182], quat: [0, 1, 0, 0]},
      {mesh: "motor_holder_so101_wrist_v1", pos: [-0.0648499, -0.032, 0.018], quat: [3.92687e-16, -1, -1.9186e-15, -6.38378e-16]},
      {mesh: "sts3215_03a_v1", pos: [-0.1224, 0.0052, 0.0187], quat: [7.21645e-16, 1.56949e-15, 1, -3.33067e-16]},
    ],
    sites: [],
  },
  {
    name: "wrist", pos: [-0.1349, 0.0052, 3.62355e-17], quat: [0.707107, 9.58722e-16, -7.51313e-16, -0.707107], joint: "wrist_flex",
    geoms: [
      {mesh: "sts3215_03a_no_horn_v1", pos: [8.32667e-17, -0.0424, 0.0306], quat: [0.5, 0.5, 0.5, -0.5]},
      {mesh: "wrist_roll_pitch_so101_v2", pos: [0, -0.028, 0.0181], quat: [0.5, -0.5, -0.5, -0.5]},
    ],
    sites: [],
  },
  {
    name: "gripper", pos: [5.55112e-17, -0.0611, 0.0181], quat: [0.0172091, -0.0172091, 0.706897, 0.706897], joint: "wrist_roll",
    geoms: [
      {mesh: "sts3215_03a_v1", pos: [0.0077, 0.0001, -0.0234], quat: [0.707107, -0.707107, 1.66015e-15, 6.45094e-15]},
      {mesh: "wrist_roll_follower_so101_v1", pos: [8.32667e-17, -0.000218214, 0.000949706], quat: [0, 1, 0, 0]},
    ],
    sites: [{name: "gripperframe", pos: [-0.0079, -0.000218121, -0.0981274], quat: [0.707107, -0, 0.707107, -2.37788e-17]}],
  },
  {
    name: "moving_jaw_so101_v1", pos: [0.0202, 0.0188, -0.0234], quat: [0.707107, 0.707107, -1.85362e-08, 1.85362e-08], joint: "gripper",
    geoms: [
      {mesh: "moving_jaw_so101_v1", pos: [-5.55112e-17, -5.55112e-17, 0.0189], quat: [1, -0, 3.00524e-16, -2.00834e-17]},
    ],
    sites: [],
  },
];

// 13 个官方 SO-101 STL；每个文件只 fetch 一次，网格几何在实体臂/虚影臂/主臂之间复用。
const MESH_NAMES = [
  "base_motor_holder_so101_v1", "base_so101_v2", "sts3215_03a_v1", "waveshare_mounting_plate_so101_v2",
  "motor_holder_so101_base_v1", "rotation_pitch_so101_v1", "upper_arm_so101_v1", "under_arm_so101_v1",
  "motor_holder_so101_wrist_v1", "sts3215_03a_no_horn_v1", "wrist_roll_pitch_so101_v2",
  "wrist_roll_follower_so101_v1", "moving_jaw_so101_v1",
];
const MESH_BASE_URL = "/static/meshes/";
const DUAL_HALF_GAP_M = 0.24;

// 真实米制相机预设（单臂居中 / 双臂并排；整臂高约 0.40 m）。
const SINGLE_VIEW_PRESETS = {
  iso: {position: [0.52, 0.36, 0.52], target: [0.10, 0.14, 0.0]},
  front: {position: [0.68, 0.20, 0.0], target: [0.10, 0.14, 0.0]},
  side: {position: [0.10, 0.20, 0.62], target: [0.10, 0.14, 0.0]},
  top: {position: [0.10, 0.72, 0.01], target: [0.10, 0.14, 0.0]},
};
const DUAL_VIEW_PRESETS = {
  iso: {position: [0.94, 0.51, 0.34], target: [0.14, 0.13, -0.02]},
  front: {position: [0.96, 0.28, 0.0], target: [0.10, 0.14, 0.0]},
  side: {position: [0.12, 0.26, 0.98], target: [0.12, 0.14, 0.0]},
  top: {position: [0.12, 1.02, 0.01], target: [0.12, 0.12, 0.0]},
};

const COLORS = {
  background: "#e8edf2",
  print: "#c8963e",
  leaderSolid: "#44797c",
  servo: "#252a32",
  ghost: "#1d4ed8",
  leader: "#0f766e",
  gridMajor: "#9aa7b2",
  gridMinor: "#c6d0d8",
  table: "#f4f6f8",
  labelBg: "#f8fafc",
  labelInk: "#172b38",
  trajectory: "#1d4ed8",
};

const doc = typeof document !== "undefined" ? document : null;
const root = typeof window !== "undefined" ? window : globalThis;

function setText(id, text) {
  const node = doc ? doc.getElementById(id) : null;
  if (node) node.textContent = String(text);
}

function setHidden(id, hidden) {
  const node = doc ? doc.getElementById(id) : null;
  if (node) node.hidden = !!hidden;
}

function isServoMesh(name) {
  return name.indexOf("sts3215") === 0;
}

// ---------------------------------------------------------------- STL 解析

function parseBinaryStl(view, triCount) {
  const positions = new Float32Array(triCount * 9);
  const normals = new Float32Array(triCount * 9);
  let offset = 84;
  for (let i = 0; i < triCount; i += 1) {
    const fileNx = view.getFloat32(offset, true);
    const fileNy = view.getFloat32(offset + 4, true);
    const fileNz = view.getFloat32(offset + 8, true);
    offset += 12;
    for (let v = 0; v < 3; v += 1) {
      const base = i * 9 + v * 3;
      positions[base] = view.getFloat32(offset, true);
      positions[base + 1] = view.getFloat32(offset + 4, true);
      positions[base + 2] = view.getFloat32(offset + 8, true);
      offset += 12;
    }
    offset += 2; // attribute byte count
    const a = i * 9;
    const ax = positions[a], ay = positions[a + 1], az = positions[a + 2];
    const bx = positions[a + 3], by = positions[a + 4], bz = positions[a + 5];
    const cx = positions[a + 6], cy = positions[a + 7], cz = positions[a + 8];
    const ux = bx - ax, uy = by - ay, uz = bz - az;
    const vx = cx - ax, vy = cy - ay, vz = cz - az;
    let nx = uy * vz - uz * vy;
    let ny = uz * vx - ux * vz;
    let nz = ux * vy - uy * vx;
    const length = Math.sqrt(nx * nx + ny * ny + nz * nz);
    if (length > 1e-12) { nx /= length; ny /= length; nz /= length; }
    else { nx = fileNx; ny = fileNy; nz = fileNz; }
    for (let v = 0; v < 3; v += 1) {
      const base = i * 9 + v * 3;
      normals[base] = nx; normals[base + 1] = ny; normals[base + 2] = nz;
    }
  }
  return {positions, normals};
}

function parseAsciiStl(text) {
  const coords = [];
  const pattern = /vertex\s+([+-]?\d*\.?\d+(?:[eE][+-]?\d+)?)\s+([+-]?\d*\.?\d+(?:[eE][+-]?\d+)?)\s+([+-]?\d*\.?\d+(?:[eE][+-]?\d+)?)/g;
  let match = pattern.exec(text);
  while (match) {
    coords.push(Number(match[1]), Number(match[2]), Number(match[3]));
    match = pattern.exec(text);
  }
  const triCount = Math.floor(coords.length / 9);
  const positions = new Float32Array(triCount * 9);
  const normals = new Float32Array(triCount * 9);
  for (let i = 0; i < triCount; i += 1) {
    const a = i * 9;
    for (let k = 0; k < 9; k += 1) positions[a + k] = coords[a + k];
    const ax = positions[a], ay = positions[a + 1], az = positions[a + 2];
    const bx = positions[a + 3], by = positions[a + 4], bz = positions[a + 5];
    const cx = positions[a + 6], cy = positions[a + 7], cz = positions[a + 8];
    const ux = bx - ax, uy = by - ay, uz = bz - az;
    const vx = cx - ax, vy = cy - ay, vz = cz - az;
    let nx = uy * vz - uz * vy;
    let ny = uz * vx - ux * vz;
    let nz = ux * vy - uy * vx;
    const length = Math.sqrt(nx * nx + ny * ny + nz * nz);
    if (length > 1e-12) { nx /= length; ny /= length; nz /= length; } else { nx = 0; ny = 0; nz = 1; }
    for (let v = 0; v < 3; v += 1) {
      const base = a + v * 3;
      normals[base] = nx; normals[base + 1] = ny; normals[base + 2] = nz;
    }
  }
  return {positions, normals};
}

function parseStl(arrayBuffer) {
  if (arrayBuffer.byteLength >= 84) {
    const view = new DataView(arrayBuffer);
    const triCount = view.getUint32(80, true);
    // 二进制 STL 的长度是确定的：80 字节头 + 4 字节计数 + 50 字节/三角。
    if (triCount > 0 && 84 + triCount * 50 === arrayBuffer.byteLength) {
      return parseBinaryStl(view, triCount);
    }
  }
  const text = new TextDecoder("utf-8").decode(arrayBuffer);
  if (/facet\s+normal/i.test(text) || /vertex/i.test(text)) return parseAsciiStl(text);
  throw new Error("无法识别的 STL 文件格式");
}

function toGeometry(parsed) {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(parsed.positions, 3));
  geometry.setAttribute("normal", new THREE.BufferAttribute(parsed.normals, 3));
  geometry.computeBoundingBox();
  geometry.computeBoundingSphere();
  return geometry;
}

const geometryCache = new Map();

function loadGeometry(name) {
  if (!geometryCache.has(name)) {
    geometryCache.set(name, fetch(MESH_BASE_URL + name + ".stl", {cache: "no-store"})
      .then((response) => {
        if (!response.ok) throw new Error("STL 读取失败 " + response.status);
        return response.arrayBuffer();
      })
      .then(parseStl)
      .then(toGeometry));
  }
  return geometryCache.get(name);
}

// ---------------------------------------------------------------- 姿态映射

function clampNumber(value, low, high) {
  if (!Number.isFinite(value)) return low;
  return Math.min(high, Math.max(low, value));
}

function sanitizeRaw6(raw) {
  if (!raw) return null;
  let values = null;
  if (Array.isArray(raw) && raw.length === 6) {
    values = raw.map((item) => (item && typeof item === "object" ? item.raw : item));
  } else if (typeof raw === "object") {
    values = JOINT_ORDER.map((name) => (raw[name] && typeof raw[name] === "object" ? raw[name].raw : raw[name]));
  }
  if (!values || values.some((v) => !Number.isFinite(Number(v)))) return null;
  return values.map((v) => clampNumber(Number(v), 0, 4095));
}

function softLimitFor(limitsJoints, index) {
  if (!Array.isArray(limitsJoints)) return null;
  const name = JOINT_ORDER[index];
  const row = limitsJoints.find((j) => j && j.name === name) || limitsJoints[index];
  if (!row) return null;
  const low = Number(row.min !== undefined ? row.min : row.range_min);
  const high = Number(row.max !== undefined ? row.max : row.range_max);
  if (!Number.isFinite(low) || !Number.isFinite(high) || low >= high) return null;
  return {low, high};
}

function rawToJointRad(index, raw) {
  const name = JOINT_ORDER[index];
  const range = JOINT_RANGE_RAD[name];
  const angle = JOINT_SIGN[name] * (raw - RAW_CENTER) * (TWO_PI / COUNTS_PER_REV) + JOINT_OFFSET_RAD[name];
  return clampNumber(angle, range[0], range[1]);
}

// ---------------------------------------------------------------- 机械臂装配

function createArmRig() {
  const armRoot = new THREE.Group();
  armRoot.name = "so101-arm-root";
  // MuJoCo Z-up -> Three.js Y-up。
  armRoot.rotation.x = -Math.PI / 2;
  const pivots = {};
  const frames = {};
  const slots = [];
  const baseMeshes = [];
  let parent = armRoot;
  let tcpNode = null;
  LINKS.forEach((link) => {
    const bodyFrame = new THREE.Group();
    bodyFrame.name = link.name;
    frames[link.name] = bodyFrame;
    bodyFrame.position.set(link.pos[0], link.pos[1], link.pos[2]);
    // MuJoCo 四元数顺序为 (w, x, y, z)；Three.js Quaternion.set 为 (x, y, z, w)。
    bodyFrame.quaternion.set(link.quat[1], link.quat[2], link.quat[3], link.quat[0]);
    parent.add(bodyFrame);
    let container = bodyFrame;
    if (link.joint) {
      const jointPivot = new THREE.Group();
      jointPivot.name = link.joint + "-pivot";
      bodyFrame.add(jointPivot);
      pivots[link.joint] = jointPivot;
      container = jointPivot;
    }
    link.geoms.forEach((geom) => {
      slots.push({geom, container, isBase: link.name === "base"});
    });
    link.sites.forEach((site) => {
      const node = new THREE.Group();
      node.name = site.name;
      node.position.set(site.pos[0], site.pos[1], site.pos[2]);
      node.quaternion.set(site.quat[1], site.quat[2], site.quat[3], site.quat[0]);
      container.add(node);
      if (site.name === "gripperframe") tcpNode = node;
    });
    parent = container;
  });

  const rig = {
    armRoot, pivots, frames, slots, baseMeshes, tcpNode, meshes: [], mode: "solid",
    setPose(rad6) {
      JOINT_ORDER.forEach((name, index) => {
        const pivot = pivots[name];
        if (pivot) pivot.rotation.z = rad6[index];
      });
    },
    setMode(mode) {
      rig.mode = mode;
      armRoot.visible = mode !== "hidden";
      rig.meshes.forEach((mesh) => applyMeshMaterial(mesh, mode));
    },
    tcpWorld(target) {
      armRoot.updateMatrixWorld(true);
      return tcpNode.getWorldPosition(target);
    },
  };
  return rig;
}

// ---------------------------------------------------------------- 腕部相机与工位

function buildWristCamera(rig) {
  const parent = rig.frames.gripper || rig.frames.wrist;
  if (!parent) return null;
  const group = new THREE.Group();
  group.name = "so101-wrist-camera";
  const bodyMat = new THREE.MeshStandardMaterial({color: "#34404d", roughness: 0.48, metalness: 0.36});
  const lensMat = new THREE.MeshStandardMaterial({color: "#151a20", roughness: 0.28, metalness: 0.55});
  const body = new THREE.Mesh(new THREE.BoxGeometry(0.030, 0.024, 0.022), bodyMat);
  body.position.set(0, -0.018, -0.036);
  group.add(body);
  const lens = new THREE.Mesh(new THREE.CylinderGeometry(0.0075, 0.0075, 0.012, 16), lensMat);
  lens.rotation.x = Math.PI / 2;
  lens.position.set(0, -0.018, -0.050);
  group.add(lens);
  const mount = new THREE.Mesh(new THREE.BoxGeometry(0.010, 0.018, 0.010), bodyMat);
  mount.position.set(0, -0.004, -0.030);
  group.add(mount);

  const frustumGeometry = new THREE.BufferGeometry();
  const near = 0.012;
  const far = 0.085;
  const spread = 0.032;
  const corners = [
    [-spread, -spread, far], [spread, -spread, far],
    [spread, spread, far], [-spread, spread, far],
  ];
  const vertices = [];
  corners.forEach((corner) => {
    vertices.push(0, 0, near, corner[0], corner[1], corner[2]);
  });
  for (let index = 0; index < 4; index += 1) {
    const a = corners[index];
    const b = corners[(index + 1) % 4];
    vertices.push(a[0], a[1], a[2], b[0], b[1], b[2]);
  }
  frustumGeometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(vertices), 3));
  const frustum = new THREE.LineSegments(
    frustumGeometry,
    new THREE.LineBasicMaterial({color: COLORS.ghost, transparent: true, opacity: 0.75}),
  );
  frustum.position.set(0, -0.018, -0.050);
  frustum.name = "so101-wrist-camera-frustum";
  group.add(frustum);
  group.visible = true;
  frustum.visible = true;
  parent.add(group);
  return {group, frustum};
}

function makeWorkcellLabel(text, color) {
  if (!doc || !doc.createElement) return null;
  const canvas = doc.createElement("canvas");
  canvas.width = 128;
  canvas.height = 64;
  const ctx = canvas.getContext && canvas.getContext("2d");
  if (!ctx) return null;
  ctx.fillStyle = "#f8fafc";
  ctx.fillRect(0, 0, 128, 64);
  ctx.strokeStyle = color;
  ctx.lineWidth = 6;
  ctx.strokeRect(3, 3, 122, 58);
  ctx.fillStyle = "#172b38";
  ctx.font = '700 34px system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif';
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, 64, 34);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({map: texture, transparent: true, depthWrite: false}));
  sprite.scale.set(0.055, 0.0275, 1);
  return sprite;
}

function buildWorkcell() {
  const group = new THREE.Group();
  group.name = "so101-workcell";
  const trayMat = new THREE.MeshStandardMaterial({color: "#dfe6ec", roughness: 0.86, metalness: 0.0});
  const rimMat = new THREE.MeshStandardMaterial({color: "#8fa0ad", roughness: 0.7, metalness: 0.1});
  const blockMat = new THREE.MeshStandardMaterial({color: "#b8792b", roughness: 0.72, metalness: 0.05});
  const obstacleMat = new THREE.MeshStandardMaterial({color: "#9aa8b3", roughness: 0.8, metalness: 0.05});
  const makeTray = (labelText, color) => {
    const tray = new THREE.Group();
    const base = new THREE.Mesh(new THREE.BoxGeometry(0.11, 0.006, 0.11), trayMat);
    base.position.y = 0.003;
    base.receiveShadow = true;
    tray.add(base);
    const rim = new THREE.Mesh(new THREE.BoxGeometry(0.116, 0.010, 0.116), rimMat);
    rim.position.y = 0.006;
    tray.add(rim);
    const cut = new THREE.Mesh(new THREE.BoxGeometry(0.100, 0.012, 0.100), trayMat);
    cut.position.y = 0.009;
    tray.add(cut);
    const label = makeWorkcellLabel(labelText, color);
    if (label) {
      label.position.set(0, 0.052, -0.042);
      tray.add(label);
    }
    return tray;
  };
  const trayA = makeTray("A", "#145c85");
  const trayB = makeTray("B", "#1b6e49");
  const block = new THREE.Mesh(new THREE.BoxGeometry(0.022, 0.022, 0.022), blockMat);
  block.castShadow = true;
  const obstacle = new THREE.Mesh(new THREE.BoxGeometry(0.050, 0.060, 0.085), obstacleMat);
  obstacle.castShadow = true;
  obstacle.receiveShadow = true;
  group.add(trayA, trayB, block, obstacle);
  scene.add(group);
  return {group, trayA, trayB, block, obstacle};
}

function positionWorkcell() {
  if (!workcell || !rigs) return;
  const cfg = state.workcell;
  const base = rigs.follower.armRoot.position;
  const tableY = state.baseLiftM;
  workcell.trayA.position.set(base.x + cfg.ax, tableY, base.z + cfg.az);
  workcell.trayB.position.set(base.x + cfg.bx, tableY, base.z + cfg.bz);
  workcell.block.position.set(
    base.x + cfg.ax + cfg.blockX,
    tableY + 0.006 + 0.011,
    base.z + cfg.az + cfg.blockZ,
  );
  workcell.obstacle.position.set(
    base.x + (cfg.ax + cfg.bx) / 2,
    tableY + Math.max(0.01, cfg.obstacleHeight) / 2,
    base.z + (cfg.az + cfg.bz) / 2,
  );
  workcell.obstacle.scale.y = Math.max(0.01, cfg.obstacleHeight) / 0.060;
}

function workcellNumber(value, fallback) {
  const number = Number(value);
  return Number.isFinite(number) ? number : fallback;
}

function applyWorkcellConfig(cfg) {
  if (!cfg || typeof cfg !== "object") return;
  state.workcell = {
    ax: clampNumber(workcellNumber(cfg.ax, 0.22), 0.10, 0.34),
    az: clampNumber(workcellNumber(cfg.az, -0.11), -0.18, 0.18),
    bx: clampNumber(workcellNumber(cfg.bx, 0.22), 0.10, 0.34),
    bz: clampNumber(workcellNumber(cfg.bz, 0.11), -0.18, 0.18),
    blockX: clampNumber(workcellNumber(cfg.blockX, 0), -0.03, 0.03),
    blockZ: clampNumber(workcellNumber(cfg.blockZ, 0), -0.03, 0.03),
    obstacleHeight: clampNumber(workcellNumber(cfg.obstacleHeight, 0.06), 0.01, 0.18),
  };
  positionWorkcell();
}

function invert3(m) {
  const a = m[0][0], b = m[0][1], c = m[0][2];
  const d = m[1][0], e = m[1][1], f = m[1][2];
  const g = m[2][0], h = m[2][1], i = m[2][2];
  const det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g);
  if (!Number.isFinite(det) || Math.abs(det) < 1e-14) return null;
  const inv = 1 / det;
  return [
    [(e * i - f * h) * inv, (c * h - b * i) * inv, (b * f - c * e) * inv],
    [(f * g - d * i) * inv, (a * i - c * g) * inv, (c * d - a * f) * inv],
    [(d * h - e * g) * inv, (b * g - a * h) * inv, (a * e - b * d) * inv],
  ];
}

function solveWorkcellIK(worldPoint, seedRaw, limitsJoints) {
  if (!rigs || !rigs.fk) return {raw: seedRaw.slice(), error: Infinity};
  const rig = rigs.fk;
  rig.armRoot.position.copy(rigs.follower.armRoot.position);
  rig.armRoot.visible = false;
  const root = rig.armRoot.position;
  // Three.js world (x, y, z) -> MuJoCo local (x, y, z) with armRoot rotated -90deg about X.
  const target = new THREE.Vector3(
    worldPoint.x - root.x,
    -(worldPoint.z - root.z),
    worldPoint.y - root.y,
  );
  let raw = seedRaw.map((value) => clampNumber(Number(value), 0, 4095));
  const clampAll = () => raw.map((value, index) => {
    const limit = softLimitFor(limitsJoints, index);
    return limit ? clampNumber(value, limit.low, limit.high) : clampNumber(value, 0, 4095);
  });
  raw = clampAll();
  const point = new THREE.Vector3();
  const probe = new THREE.Vector3();
  const gain = 0.55;
  const damping = 1e-4;
  for (let iteration = 0; iteration < 90; iteration += 1) {
    rig.setPose(raw.map((value, index) => rawToJointRad(index, value)));
    rig.tcpWorld(point);
    const error = new THREE.Vector3().subVectors(target, point);
    if (error.length() < 0.0008) break;
    const jacobian = [[], [], []];
    for (let joint = 0; joint < 4; joint += 1) {
      const original = raw[joint];
      const nudged = raw.slice();
      nudged[joint] = clampNumber(original + 8, 0, 4095);
      rig.setPose(nudged.map((value, index) => rawToJointRad(index, value)));
      rig.tcpWorld(probe);
      const delta = nudged[joint] - original;
      jacobian[0].push((probe.x - point.x) / delta);
      jacobian[1].push((probe.y - point.y) / delta);
      jacobian[2].push((probe.z - point.z) / delta);
    }
    const jjt = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
    for (let row = 0; row < 3; row += 1) {
      for (let col = 0; col < 3; col += 1) {
        let sum = row === col ? damping * damping : 0;
        for (let k = 0; k < 4; k += 1) sum += jacobian[row][k] * jacobian[col][k];
        jjt[row][col] = sum;
      }
    }
    const inverse = invert3(jjt);
    if (!inverse) break;
    const e = [error.x, error.y, error.z];
    const w = [0, 0, 0];
    for (let row = 0; row < 3; row += 1) {
      w[row] = inverse[row][0] * e[0] + inverse[row][1] * e[1] + inverse[row][2] * e[2];
    }
    for (let joint = 0; joint < 4; joint += 1) {
      const dq = jacobian[0][joint] * w[0] + jacobian[1][joint] * w[1] + jacobian[2][joint] * w[2];
      raw[joint] += clampNumber(dq * gain, -90, 90);
    }
    raw = clampAll();
  }
  rig.setPose(raw.map((value, index) => rawToJointRad(index, value)));
  rig.tcpWorld(point);
  return {raw: raw.map((value) => Math.round(value)), error: point.distanceTo(target)};
}

function buildWorkcellWaypoints(cfg, limitsJoints) {
  if (!rigs) return {waypoints: [], reached: [], maxErrorMm: null};
  applyWorkcellConfig(cfg);
  const base = rigs.follower.armRoot.position;
  const tableY = state.baseLiftM;
  const settings = state.workcell;
  const stationA = {x: base.x + settings.ax, z: base.z + settings.az};
  const stationB = {x: base.x + settings.bx, z: base.z + settings.bz};
  const blockY = tableY + 0.006 + 0.011;
  const above = Math.max(0.10, 0.07 + settings.obstacleHeight);
  const transfer = {
    x: (stationA.x + stationB.x) / 2,
    y: tableY + above,
    z: (stationA.z + stationB.z) / 2,
  };
  const gripOpen = 2500;
  const gripClose = 1850;
  const moveRaw = [
    {x: stationA.x, y: tableY + 0.085, z: stationA.z, grip: gripOpen, phase: "pick"},
    {x: stationA.x, y: blockY, z: stationA.z, grip: gripOpen, phase: "pick"},
    {x: stationA.x, y: blockY, z: stationA.z, grip: gripClose, phase: "pick"},
    {x: stationA.x, y: tableY + 0.120, z: stationA.z, grip: gripClose, phase: "transfer"},
    {x: transfer.x, y: transfer.y, z: transfer.z, grip: gripClose, phase: "transfer"},
    {x: stationB.x, y: tableY + 0.100, z: stationB.z, grip: gripClose, phase: "place"},
    {x: stationB.x, y: blockY, z: stationB.z, grip: gripClose, phase: "place"},
    {x: stationB.x, y: blockY, z: stationB.z, grip: gripOpen, phase: "place"},
    {x: stationB.x, y: tableY + 0.085, z: stationB.z, grip: gripOpen, phase: "place"},
  ];
  const move = [];
  moveRaw.forEach((point) => {
    const last = move[move.length - 1];
    if (last && last.grip === point.grip &&
        Math.hypot(point.x - last.x, point.y - last.y, point.z - last.z) < 0.004) return;
    move.push(point);
  });
  let seed = (state.liveRaw || STANDBY_RAW).slice();
  const waypoints = [];
  const reached = [];
  let maxError = 0;
  move.forEach((point) => {
    const result = solveWorkcellIK(point, seed, limitsJoints);
    const raw = result.raw.slice();
    raw[5] = point.grip;
    waypoints.push(raw);
    reached.push(result.error < 0.035);
    maxError = Math.max(maxError, result.error);
    seed = raw;
  });
  return {waypoints, reached, maxErrorMm: Number.isFinite(maxError) ? Math.round(maxError * 1000) : null};
}

let materials = null;

function buildMaterials() {
  if (materials) return materials;
  materials = {
    solidPrint: new THREE.MeshStandardMaterial({color: COLORS.print, roughness: 0.78, metalness: 0.04}),
    leaderSolidPrint: new THREE.MeshStandardMaterial({color: COLORS.leaderSolid, roughness: 0.76, metalness: 0.06}),
    solidServo: new THREE.MeshStandardMaterial({color: COLORS.servo, roughness: 0.52, metalness: 0.34}),
    ghost: new THREE.MeshStandardMaterial({
      color: COLORS.ghost, roughness: 0.6, metalness: 0.05, transparent: true, opacity: 0.26, depthWrite: false,
    }),
    leader: new THREE.MeshStandardMaterial({
      color: COLORS.leader, roughness: 0.6, metalness: 0.05, transparent: true, opacity: 0.30, depthWrite: false,
    }),
  };
  return materials;
}

function applyMeshMaterial(mesh, mode) {
  const set = buildMaterials();
  const isSolid = mode === "solid" || mode === "leaderSolid";
  if (mode === "solid") {
    mesh.material = isServoMesh(mesh.userData.meshName) ? set.solidServo : set.solidPrint;
  } else if (mode === "leaderSolid") {
    mesh.material = isServoMesh(mesh.userData.meshName) ? set.solidServo : set.leaderSolidPrint;
  } else if (mode === "leader") {
    mesh.material = set.leader;
  } else {
    mesh.material = set.ghost;
  }
  mesh.castShadow = isSolid;
  mesh.receiveShadow = isSolid;
  mesh.renderOrder = isSolid ? 0 : 2;
}

// ---------------------------------------------------------------- 引擎状态

const state = {
  ready: false,
  webgl: false,
  meshesLoaded: 0,
  meshesTotal: MESH_NAMES.length,
  meshErrors: [],
  framesRendered: 0,
  liveRaw: null,
  ghostRaw: null,
  leaderRaw: null,
  ghostVisible: true,
  standbyActive: false,
  sourceMode: "auto",
  layoutMode: "side_by_side",
  sideBySideActive: false,
  sourceLabel: "",
  limitsJoints: null,
  baseLiftM: 0,
  tcpMm: null,
  previewActive: false,
  viewName: "iso",
  wristCameraVisible: true,
  wristFrustumVisible: true,
  workcell: {ax: 0.22, az: -0.11, bx: 0.22, bz: 0.11, blockX: 0, blockZ: 0, obstacleHeight: 0.06},
};

let renderer = null;
let scene = null;
let camera = null;
let controls = null;
let rigs = null;
let singlePadGroup = null;
let dualStageGroup = null;
let previewLine = null;
let wristCamera = null;
let workcell = null;
let previewRaf = 0;
let previewRestoreGhost = null;
let rafId = 0;

const tcpVector = new THREE.Vector3();

function formatMm(value) {
  return (value * 1000).toFixed(1);
}

function refreshTcpReadout() {
  if (!rigs) return;
  let rig = null;
  if (state.standbyActive) rig = rigs.follower;
  else if (state.sourceMode === "leader" && state.leaderRaw) rig = rigs.leader;
  else if (state.liveRaw) rig = rigs.follower;
  else if (state.leaderRaw) rig = rigs.leader;
  if (!rig || rig.armRoot.visible === false) {
    state.tcpMm = null;
    setText("tcpReadout", "TCP 未就绪");
    return;
  }
  rig.tcpWorld(tcpVector);
  // 扣除底座水平偏移（保持 Y 相对 y=0 工作台面），确保并排/叠合切换不漂移 TCP 毫米读数。
  const localX = tcpVector.x - rig.armRoot.position.x;
  const localY = tcpVector.y;
  const localZ = tcpVector.z - rig.armRoot.position.z;
  state.tcpMm = {x: localX * 1000, y: localY * 1000, z: localZ * 1000};
  setText("tcpReadout", "X " + formatMm(localX) + " / Y " + formatMm(localY) + " / Z " + formatMm(localZ) + " mm");
}

function applyRawToRig(rig, raw6) {
  if (!rig) return;
  if (!raw6) { rig.setMode("hidden"); return; }
  rig.setPose(JOINT_ORDER.map((_, index) => rawToJointRad(index, raw6[index])));
}

function refreshSourceModes() {
  if (!rigs) return;
  const prevSideBySide = state.sideBySideActive;
  // 显式选择主臂但主臂尚未挂载时回退到自动源，避免视口里什么都没有。
  const effectiveSource = state.sourceMode === "leader" && !state.leaderRaw ? "auto" : state.sourceMode;
  // 并排模式下即使尚未连接任何真实串口（待机），也默认左右并排展示两台 SO-101：
  // 左 7.4V 主臂（只读参考）+ 右 12V 从臂（待机/实时）。仅叠合或显示源=12V 从臂时回单臂。
  const sideBySideActive = state.layoutMode === "side_by_side" && effectiveSource === "auto";
  state.sideBySideActive = sideBySideActive;

  if (sideBySideActive) {
    state.standbyActive = !state.liveRaw && !state.leaderRaw;
    rigs.leader.armRoot.position.z = DUAL_HALF_GAP_M;
    rigs.follower.armRoot.position.z = -DUAL_HALF_GAP_M;
    rigs.ghost.armRoot.position.z = -DUAL_HALF_GAP_M;
    rigs.fk.armRoot.position.z = -DUAL_HALF_GAP_M;
    applyRawToRig(rigs.leader, state.leaderRaw || STANDBY_LEADER_RAW);
    rigs.leader.setMode("leaderSolid");
    applyRawToRig(rigs.follower, state.liveRaw || STANDBY_RAW);
    rigs.follower.setMode("solid");
    if (dualStageGroup) dualStageGroup.visible = true;
    if (singlePadGroup) singlePadGroup.visible = false;
  } else {
    rigs.leader.armRoot.position.z = 0;
    rigs.follower.armRoot.position.z = 0;
    rigs.ghost.armRoot.position.z = 0;
    rigs.fk.armRoot.position.z = 0;
    if (dualStageGroup) dualStageGroup.visible = false;
    if (singlePadGroup) singlePadGroup.visible = true;

    state.standbyActive = !state.liveRaw && !state.leaderRaw;
    if (state.standbyActive) {
      applyRawToRig(rigs.follower, STANDBY_RAW);
      rigs.follower.setMode("solid");
      rigs.leader.setMode("hidden");
    } else if (effectiveSource === "leader") {
      rigs.follower.setMode("hidden");
      rigs.leader.setMode("leaderSolid");
    } else if (effectiveSource === "follower") {
      if (state.liveRaw) {
        applyRawToRig(rigs.follower, state.liveRaw);
      } else {
        state.standbyActive = true;
        applyRawToRig(rigs.follower, STANDBY_RAW);
      }
      rigs.follower.setMode("solid");
      rigs.leader.setMode("hidden");
    } else if (state.liveRaw && state.leaderRaw) {
      // 同轴叠合模式：12V 从臂实体 + 7.4V 主臂半透明参考。
      applyRawToRig(rigs.follower, state.liveRaw);
      rigs.follower.setMode("solid");
      rigs.leader.setMode("leader");
    } else if (state.liveRaw) {
      applyRawToRig(rigs.follower, state.liveRaw);
      rigs.follower.setMode("solid");
      rigs.leader.setMode("hidden");
    } else {
      rigs.follower.setMode("hidden");
      rigs.leader.setMode("leaderSolid");
    }
  }

  if (previewLine) previewLine.position.z = sideBySideActive ? -DUAL_HALF_GAP_M : 0;
  if (state.ghostRaw && state.ghostVisible) rigs.ghost.setMode("ghost");
  else rigs.ghost.setMode("hidden");
  if (prevSideBySide !== sideBySideActive) applyView(state.viewName);
  positionWorkcell();
  refreshTcpReadout();
}

function updateMeshProgress() {
  setText("stlProgress", state.meshesLoaded + "/" + state.meshesTotal);
}

function attachGeometries() {
  const unique = new Set();
  rigs.list.forEach((rig) => rig.slots.forEach((slot) => unique.add(slot.geom.mesh)));
  unique.forEach((name) => {
    loadGeometry(name).then((geometry) => {
      state.meshesLoaded += 1;
      rigs.list.forEach((rig) => {
        rig.slots.forEach((slot) => {
          if (slot.geom.mesh !== name) return;
          const mesh = new THREE.Mesh(geometry, buildMaterials().solidPrint);
          mesh.userData.meshName = name;
          mesh.position.set(slot.geom.pos[0], slot.geom.pos[1], slot.geom.pos[2]);
          mesh.quaternion.set(slot.geom.quat[1], slot.geom.quat[2], slot.geom.quat[3], slot.geom.quat[0]);
          slot.container.add(mesh);
          rig.meshes.push(mesh);
          if (slot.isBase) rig.baseMeshes.push(mesh);
          applyMeshMaterial(mesh, rig.mode);
        });
      });
      updateMeshProgress();
      if (state.meshesLoaded + state.meshErrors.length === state.meshesTotal) settleBaseOnTable();
    }).catch((error) => {
      state.meshErrors.push(name + ": " + (error && error.message ? error.message : String(error)));
      updateMeshProgress();
      if (state.meshesLoaded + state.meshErrors.length === state.meshesTotal) settleBaseOnTable();
    });
  });
}

// 让底座平稳落在 y=0 工作台面：按底座连杆网格的最低点整体抬升一次。
function settleBaseOnTable() {
  if (!rigs || state.baseLiftM !== 0) return;
  const base = rigs.follower;
  if (!base.baseMeshes.length) return;
  base.armRoot.position.y = 0;
  base.armRoot.updateMatrixWorld(true);
  const box = new THREE.Box3();
  base.baseMeshes.forEach((mesh) => box.expandByObject(mesh));
  if (!Number.isFinite(box.min.y)) return;
  state.baseLiftM = -box.min.y;
  rigs.list.forEach((rig) => { rig.armRoot.position.y = state.baseLiftM; });
  rigs.fk.armRoot.position.y = state.baseLiftM;
  positionWorkcell();
  refreshTcpReadout();
}

function resizeRenderer() {
  if (!renderer || !camera) return;
  const host = doc ? doc.getElementById("viewerHost") : null;
  const width = host ? host.clientWidth : 0;
  const height = host ? host.clientHeight : 0;
  if (!width || !height) return;
  renderer.setSize(width, height, false);
  camera.aspect = width / height;
  camera.updateProjectionMatrix();
}

function renderFrame() {
  if (!renderer || !scene || !camera) return;
  if (doc && doc.hidden) { rafId = 0; return; }
  if (controls) controls.update();
  renderer.render(scene, camera);
  state.framesRendered += 1;
  rafId = root.requestAnimationFrame ? root.requestAnimationFrame(renderFrame) : 0;
}

function startLoop() {
  if (!rafId) renderFrame();
}

function applyView(viewName) {
  const presets = state.sideBySideActive ? DUAL_VIEW_PRESETS : SINGLE_VIEW_PRESETS;
  const preset = presets[viewName] || presets.iso;
  state.viewName = presets[viewName] ? viewName : "iso";
  if (!camera || !controls) return;
  camera.position.set(preset.position[0], preset.position[1], preset.position[2]);
  controls.target.set(preset.target[0], preset.target[1], preset.target[2]);
  controls.update();
}

function createGroundLabelPlate(text, accentColor, zOffset) {
  if (!doc || !doc.createElement) return null;
  const canvas = doc.createElement("canvas");
  canvas.width = 512;
  canvas.height = 128;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = COLORS.labelBg;
  ctx.fillRect(4, 4, canvas.width - 8, canvas.height - 8);
  ctx.fillStyle = accentColor;
  ctx.fillRect(4, 4, 20, canvas.height - 8);
  ctx.strokeStyle = accentColor;
  ctx.lineWidth = 6;
  ctx.strokeRect(4, 4, canvas.width - 8, canvas.height - 8);
  ctx.fillStyle = COLORS.labelInk;
  ctx.font = '700 44px system-ui, -apple-system, "Segoe UI", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif';
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, 266, 66);

  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  if (renderer && renderer.capabilities && renderer.capabilities.getMaxAnisotropy) {
    texture.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  }
  const plate = new THREE.Mesh(
    new THREE.PlaneGeometry(0.26, 0.064),
    new THREE.MeshBasicMaterial({map: texture, transparent: true, depthWrite: false}),
  );
  plate.rotation.order = "YXZ";
  plate.rotation.x = -Math.PI / 2;
  plate.rotation.y = Math.PI / 2;
  plate.position.set(0.215, 0.002, zOffset);
  plate.renderOrder = 1;
  return plate;
}

function buildWorkbenchPads() {
  const tableMat = new THREE.MeshStandardMaterial({color: COLORS.table, roughness: 0.9, metalness: 0.0});
  const singleGroup = new THREE.Group();
  singleGroup.name = "so101-single-pad";
  const singleCircle = new THREE.Mesh(new THREE.CircleGeometry(0.22, 64), tableMat);
  singleCircle.rotation.x = -Math.PI / 2;
  singleCircle.position.y = 0.0006;
  singleCircle.receiveShadow = true;
  singleGroup.add(singleCircle);
  const singleRing = new THREE.Mesh(
    new THREE.RingGeometry(0.217, 0.222, 64),
    new THREE.MeshStandardMaterial({color: COLORS.gridMajor, roughness: 0.85, metalness: 0.0}),
  );
  singleRing.rotation.x = -Math.PI / 2;
  singleRing.position.y = 0.0012;
  singleRing.receiveShadow = true;
  singleGroup.add(singleRing);

  const dualGroup = new THREE.Group();
  dualGroup.name = "so101-dual-stage";
  const addBay = (zOffset, accentColor, labelText) => {
    const pad = new THREE.Mesh(new THREE.CircleGeometry(0.165, 64), tableMat);
    pad.rotation.x = -Math.PI / 2;
    pad.position.set(0, 0.0006, zOffset);
    pad.receiveShadow = true;
    dualGroup.add(pad);
    const ring = new THREE.Mesh(
      new THREE.RingGeometry(0.162, 0.172, 64),
      new THREE.MeshStandardMaterial({color: accentColor, roughness: 0.72, metalness: 0.08}),
    );
    ring.rotation.x = -Math.PI / 2;
    ring.position.set(0, 0.0012, zOffset);
    ring.receiveShadow = true;
    dualGroup.add(ring);
    const plate = createGroundLabelPlate(labelText, accentColor, zOffset);
    if (plate) dualGroup.add(plate);
  };
  addBay(DUAL_HALF_GAP_M, COLORS.leaderSolid, "7.4V 主臂 · 只读");
  addBay(-DUAL_HALF_GAP_M, COLORS.print, "12V 从臂");
  const divider = new THREE.Mesh(
    new THREE.PlaneGeometry(0.68, 0.004),
    new THREE.MeshBasicMaterial({color: COLORS.gridMajor}),
  );
  divider.rotation.x = -Math.PI / 2;
  divider.position.set(0.12, 0.0014, 0);
  dualGroup.add(divider);
  dualGroup.visible = false;
  return {singleGroup, dualGroup};
}

function initScene() {
  const host = doc ? doc.getElementById("viewerHost") : null;
  if (!host) return false;
  try {
    renderer = new THREE.WebGLRenderer({antialias: true, alpha: false, powerPreference: "low-power", preserveDrawingBuffer: true});
  } catch (error) {
    state.webgl = false;
    return false;
  }
  state.webgl = true;
  renderer.setPixelRatio(Math.min(root.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  let softwareWebgl = false;
  try {
    const gl = renderer.getContext();
    if (gl) {
      const ext = gl.getExtension("WEBGL_debug_renderer_info");
      const gpuRenderer = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
      softwareWebgl = /swiftshader|llvmpipe|microsoft basic render/i.test(String(gpuRenderer || ""));
    }
  } catch (_) {
    softwareWebgl = false;
  }
  renderer.shadowMap.enabled = !softwareWebgl;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  renderer.domElement.className = "viewer-canvas";
  host.appendChild(renderer.domElement);

  scene = new THREE.Scene();
  scene.background = new THREE.Color(COLORS.background);

  camera = new THREE.PerspectiveCamera(38, 1, 0.01, 10);
  camera.position.set(SINGLE_VIEW_PRESETS.iso.position[0], SINGLE_VIEW_PRESETS.iso.position[1], SINGLE_VIEW_PRESETS.iso.position[2]);

  controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.target.set(SINGLE_VIEW_PRESETS.iso.target[0], SINGLE_VIEW_PRESETS.iso.target[1], SINGLE_VIEW_PRESETS.iso.target[2]);
  controls.minDistance = 0.12;
  controls.maxDistance = 2.6;
  controls.maxPolarAngle = Math.PI / 2;
  controls.update();

  scene.add(new THREE.HemisphereLight("#ffffff", "#b8c4ce", 1.05));
  const keyLight = new THREE.DirectionalLight("#fffdf5", 1.55);
  keyLight.position.set(0.55, 0.95, 0.45);
  keyLight.castShadow = !softwareWebgl;
  keyLight.shadow.mapSize.set(2048, 2048);
  keyLight.shadow.bias = -0.0004;
  keyLight.shadow.camera.near = 0.01;
  keyLight.shadow.camera.far = 10;
  keyLight.shadow.camera.left = -0.75;
  keyLight.shadow.camera.right = 0.75;
  keyLight.shadow.camera.top = 0.75;
  keyLight.shadow.camera.bottom = -0.75;
  scene.add(keyLight);
  const fillLight = new THREE.DirectionalLight("#dfe8f0", 0.55);
  fillLight.position.set(-0.6, 0.45, -0.5);
  scene.add(fillLight);

  const grid = new THREE.GridHelper(1.20, 24, COLORS.gridMajor, COLORS.gridMinor);
  grid.position.y = 0;
  scene.add(grid);
  const pads = buildWorkbenchPads();
  singlePadGroup = pads.singleGroup;
  dualStageGroup = pads.dualGroup;
  scene.add(singlePadGroup, dualStageGroup);

  rigs = {
    follower: createArmRig(),
    leader: createArmRig(),
    ghost: createArmRig(),
    fk: createArmRig(),
    list: null,
  };
  rigs.list = [rigs.follower, rigs.leader, rigs.ghost];
  rigs.fk.armRoot.visible = false;
  scene.add(rigs.follower.armRoot, rigs.leader.armRoot, rigs.ghost.armRoot, rigs.fk.armRoot);
  rigs.follower.setMode("hidden");
  rigs.leader.setMode("hidden");
  rigs.ghost.setMode("hidden");
  wristCamera = buildWristCamera(rigs.follower);
  workcell = buildWorkcell();
  positionWorkcell();

  attachGeometries();
  resizeRenderer();
  applyView(state.viewName);
  if (root.ResizeObserver) {
    const observer = new root.ResizeObserver(() => resizeRenderer());
    observer.observe(host);
  } else {
    root.addEventListener("resize", resizeRenderer);
  }
  if (doc) doc.addEventListener("visibilitychange", () => { if (!doc.hidden) startLoop(); });
  setHidden("viewerFallback", true);
  updateMeshProgress();
  refreshTcpReadout();
  startLoop();
  return true;
}

function degrade(message) {
  state.ready = false;
  state.webgl = false;
  setHidden("viewerFallback", false);
  setText("viewerFallback", message);
  setText("stlProgress", "0/" + state.meshesTotal);
  setText("tcpReadout", "TCP 不可用");
}

// ---------------------------------------------------------------- 离线轨迹预览

function normalizeFrames(frames) {
  if (!Array.isArray(frames)) return [];
  const out = [];
  frames.forEach((frame) => {
    if (!frame) return;
    const raw = sanitizeRaw6(frame.positions || frame.raw || frame.joints || frame.motors || frame);
    if (!raw) return;
    const time = Number(frame.t !== undefined ? frame.t : frame.time);
    out.push({raw, t: Number.isFinite(time) ? time : null});
  });
  return out;
}

function frameTimeAt(frames, index) {
  if (index < frames.length - 1 && frames[index].t !== null && frames[index + 1].t !== null) {
    const span = frames[index + 1].t - frames[index].t;
    if (span > 0) return span;
  }
  return 1 / 30;
}

function buildTrajectory(frames, limitsJoints) {
  if (!scene || !rigs) return null;
  const points = [];
  const savedZ = rigs.fk.armRoot.position.z;
  rigs.fk.armRoot.position.z = 0;
  rigs.fk.armRoot.position.y = state.baseLiftM;
  frames.forEach((frame) => {
    const raw = clampRawToSoft(frame.raw, limitsJoints);
    applyRawToRig(rigs.fk, raw);
    rigs.fk.tcpWorld(tcpVector);
    points.push(tcpVector.x, tcpVector.y, tcpVector.z);
  });
  rigs.fk.armRoot.position.z = savedZ;
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(points), 3));
  const line = new THREE.Line(geometry, new THREE.LineBasicMaterial({color: COLORS.trajectory}));
  line.name = "so101-preview-trajectory";
  line.position.z = state.sideBySideActive ? -DUAL_HALF_GAP_M : 0;
  return line;
}

function clampRawToSoft(raw6, limitsJoints) {
  if (!raw6) return raw6;
  return raw6.map((value, index) => {
    const limit = softLimitFor(limitsJoints, index);
    return limit ? clampNumber(value, limit.low, limit.high) : value;
  });
}

function clearTrajectory() {
  if (previewLine && scene) {
    scene.remove(previewLine);
    previewLine.geometry.dispose();
    previewLine.material.dispose();
  }
  previewLine = null;
}

function finishPreview(done) {
  if (previewRaf && root.cancelAnimationFrame) root.cancelAnimationFrame(previewRaf);
  previewRaf = 0;
  state.previewActive = false;
  clearTrajectory();
  if (previewRestoreGhost !== null) {
    state.ghostVisible = previewRestoreGhost;
    previewRestoreGhost = null;
  }
  refreshSourceModes();
  if (typeof done === "function") done();
}

// ---------------------------------------------------------------- 对外契约

const api = {
  setLivePose(raw6, limitsJoints, sourceLabel) {
    if (Array.isArray(limitsJoints)) state.limitsJoints = limitsJoints;
    if (sourceLabel !== undefined) state.sourceLabel = String(sourceLabel || "");
    state.liveRaw = sanitizeRaw6(raw6);
    if (rigs) { applyRawToRig(rigs.follower, state.liveRaw); refreshSourceModes(); }
    if (state.sourceLabel) setText("poseSourceLabel", state.sourceLabel);
  },
  setGhostPose(raw6, limitsJoints, visible, label) {
    if (Array.isArray(limitsJoints)) state.limitsJoints = limitsJoints;
    if (state.previewActive) return;
    state.ghostRaw = sanitizeRaw6(raw6);
    if (visible !== undefined) state.ghostVisible = !!visible;
    if (label !== undefined && label) setText("ghostLabel", String(label));
    if (rigs) { applyRawToRig(rigs.ghost, state.ghostRaw); refreshSourceModes(); }
  },
  setLeaderPose(raw6, limitsJoints, visible) {
    if (Array.isArray(limitsJoints)) state.limitsJoints = limitsJoints;
    state.leaderRaw = visible === false ? null : sanitizeRaw6(raw6);
    if (rigs) { applyRawToRig(rigs.leader, state.leaderRaw); refreshSourceModes(); }
  },
  setSourceMode(mode) {
    state.sourceMode = mode === "follower" || mode === "leader" ? mode : "auto";
    refreshSourceModes();
  },
  setLayoutMode(mode) {
    state.layoutMode = mode === "overlay" ? "overlay" : "side_by_side";
    refreshSourceModes();
  },
  setGhostVisible(visible) {
    state.ghostVisible = !!visible;
    refreshSourceModes();
  },
  setCameraView(viewName) {
    applyView(viewName);
  },
  setWristCameraVisible(visible) {
    state.wristCameraVisible = !!visible;
    if (wristCamera) wristCamera.group.visible = state.wristCameraVisible;
  },
  setWristFrustumVisible(visible) {
    state.wristFrustumVisible = !!visible;
    if (wristCamera) wristCamera.frustum.visible = state.wristFrustumVisible;
  },
  setWorkcellConfig(config) {
    applyWorkcellConfig(config);
    return {ok: true, workcell: Object.assign({}, state.workcell)};
  },
  buildWorkcellWaypoints(config, limitsJoints) {
    if (Array.isArray(limitsJoints)) state.limitsJoints = limitsJoints;
    return buildWorkcellWaypoints(config, state.limitsJoints);
  },
  getWorkcellState() {
    return {ok: !!workcell, workcell: Object.assign({}, state.workcell),
            wristCameraVisible: state.wristCameraVisible, wristFrustumVisible: state.wristFrustumVisible};
  },
  playPreviewFrames(frames, limitsJoints, onProgress, onDone) {
    const normalized = normalizeFrames(frames);
    if (!normalized.length) {
      if (typeof onDone === "function") onDone();
      return false;
    }
    if (!rigs || !scene) {
      if (typeof onDone === "function") onDone();
      return false;
    }
    if (state.previewActive) finishPreview(null);
    if (Array.isArray(limitsJoints)) state.limitsJoints = limitsJoints;
    state.previewActive = true;
    previewRestoreGhost = state.ghostVisible;
    state.ghostVisible = true;
    previewLine = buildTrajectory(normalized, state.limitsJoints);
    if (previewLine) scene.add(previewLine);
    const durations = [];
    let total = 0;
    for (let i = 0; i < normalized.length - 1; i += 1) { const d = frameTimeAt(normalized, i); durations.push(d); total += d; }
    const startedAt = root.performance && root.performance.now ? root.performance.now() : Date.now();
    const tick = () => {
      if (!state.previewActive) return;
      const now = root.performance && root.performance.now ? root.performance.now() : Date.now();
      const elapsed = (now - startedAt) / 1000;
      let index = 0;
      let remaining = elapsed;
      while (index < durations.length && remaining > durations[index]) { remaining -= durations[index]; index += 1; }
      if (index >= normalized.length - 1 && durations.length) {
        state.ghostRaw = clampRawToSoft(normalized[normalized.length - 1].raw, state.limitsJoints);
        applyRawToRig(rigs.ghost, state.ghostRaw);
        refreshSourceModes();
        if (typeof onProgress === "function") onProgress(normalized.length, normalized.length, state.ghostRaw);
        finishPreview(onDone);
        return;
      }
      const current = normalized[index].raw;
      const next = normalized[Math.min(index + 1, normalized.length - 1)].raw;
      const ratio = durations.length ? clampNumber(remaining / durations[index], 0, 1) : 1;
      const blended = current.map((value, k) => value + (next[k] - value) * ratio);
      state.ghostRaw = clampRawToSoft(blended, state.limitsJoints);
      applyRawToRig(rigs.ghost, state.ghostRaw);
      refreshSourceModes();
      if (typeof onProgress === "function") onProgress(index + 1, normalized.length, state.ghostRaw);
      previewRaf = root.requestAnimationFrame ? root.requestAnimationFrame(tick) : 0;
    };
    previewRaf = root.requestAnimationFrame ? root.requestAnimationFrame(tick) : 0;
    if (!previewRaf) { state.ghostRaw = clampRawToSoft(normalized[0].raw, state.limitsJoints); finishPreview(onDone); }
    return true;
  },
  stopPreview() {
    if (!state.previewActive) return false;
    finishPreview(null);
    return true;
  },
  getDebugState() {
    const offsetOf = (rig) => (rig ? {x: rig.armRoot.position.x, y: rig.armRoot.position.y, z: rig.armRoot.position.z} : null);
    return {
      ready: state.ready,
      webgl: state.webgl,
      meshesLoaded: state.meshesLoaded,
      meshesTotal: state.meshesTotal,
      framesRendered: state.framesRendered,
      liveRaw: state.liveRaw,
      ghostRaw: state.ghostRaw,
      tcpMm: state.tcpMm,
      leaderRaw: state.leaderRaw,
      ghostVisible: state.ghostVisible,
      standbyActive: state.standbyActive,
      sourceMode: state.sourceMode,
      layoutMode: state.layoutMode,
      sideBySideActive: state.sideBySideActive,
      leaderBaseOffsetM: rigs ? offsetOf(rigs.leader) : null,
      followerBaseOffsetM: rigs ? offsetOf(rigs.follower) : null,
      ghostBaseOffsetM: rigs ? offsetOf(rigs.ghost) : null,
      leaderVisible: rigs ? rigs.leader.armRoot.visible !== false : false,
      followerVisible: rigs ? rigs.follower.armRoot.visible !== false : false,
      viewName: state.viewName,
      previewActive: state.previewActive,
      wristCameraVisible: state.wristCameraVisible,
      wristFrustumVisible: state.wristFrustumVisible,
      workcell: Object.assign({}, state.workcell),
      workcellBuilt: !!workcell,
      meshErrors: state.meshErrors.slice(),
      baseLiftMm: state.baseLiftM * 1000,
    };
  },
};

root.SO101Viewer = api;

function boot() {
  if (!doc) return;
  let ok = false;
  try {
    ok = initScene();
  } catch (error) {
    ok = false;
    state.meshErrors.push("init: " + (error && error.message ? error.message : String(error)));
  }
  if (!ok) {
    degrade("当前浏览器或显卡未提供可用的 WebGL，3D 数字孪生已降级为文字提示。六轴读回、滑块、预设点位、录制与回放不受影响。");
    return;
  }
  state.ready = true;
  refreshSourceModes();
}

if (doc) {
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", boot);
  else boot();
}
