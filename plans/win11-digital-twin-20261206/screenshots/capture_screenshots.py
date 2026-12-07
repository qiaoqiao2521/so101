#!/usr/bin/env python3
"""Headless Chrome WebGL QA runner for release_win11 digital twin console.

Starts a real local release_win11/app.py HTTP server backed by EmulatedSerial
(COM17 12V Follower + COM18 7.4V Read-Only Leader) and drives real Chromium
(SwiftShader WebGL 2.0) over Chrome DevTools Protocol to capture five
real-state screenshots and emit acceptance_report.json.
"""

from __future__ import annotations

import base64
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from unittest.mock import patch

from PIL import Image
from websockets.sync.client import connect as ws_connect

SCREENSHOT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCREENSHOT_DIR.parents[2]
RELEASE_ROOT = REPO_ROOT / "release_win11"
TESTS_ROOT = REPO_ROOT / "tests_win11"

for entry in (str(RELEASE_ROOT), str(TESTS_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import app as app_module  # noqa: E402
import so101_serial  # noqa: E402
from so101_serial import (  # noqa: E402
    ADDR_GOAL_POSITION,
    ADDR_PRESENT_POSITION,
    ADDR_TORQUE_ENABLE,
    INST_SYNC_WRITE,
    JOINT_NAMES,
    STSBus,
    expected_ids,
    load_config,
)
from test_regressions import EmulatedSerial  # noqa: E402

FOLLOWER_INIT_RAW = [2300, 1920, 2240, 1960, 2200, 2380]
LEADER_INIT_RAW = [1820, 2220, 1860, 2120, 1920, 2080]
MOCK_PORTS = [
    {"device": "COM17", "description": "SO-101 12V Follower (Emulated)"},
    {"device": "COM18", "description": "SO-101 7.4V Leader Read-Only (Emulated)"},
]


def set_emulated_pose(transport: EmulatedSerial, raw6: list[int], *, update_goal: bool = True) -> None:
    for mid, raw in enumerate(raw6, start=1):
        encoded = int(raw).to_bytes(2, "little")
        transport.memory[mid][ADDR_PRESENT_POSITION:ADDR_PRESENT_POSITION + 2] = encoded
        if update_goal:
            transport.memory[mid][ADDR_GOAL_POSITION:ADDR_GOAL_POSITION + 2] = encoded


def count_goal_writes(transport: EmulatedSerial) -> int:
    count = 0
    for packet in transport.writes:
        if len(packet) >= 6 and packet[4] == INST_SYNC_WRITE and packet[5] == ADDR_GOAL_POSITION:
            count += 1
        elif len(packet) >= 6 and packet[4] == 3 and packet[5] == ADDR_GOAL_POSITION:
            count += 1
    return count


def read_torques(transport: EmulatedSerial) -> list[int]:
    return [int(transport.memory[mid][ADDR_TORQUE_ENABLE]) for mid in range(1, 7)]


def read_present_raw(transport: EmulatedSerial) -> list[int]:
    return [
        int.from_bytes(transport.memory[mid][ADDR_PRESENT_POSITION:ADDR_PRESENT_POSITION + 2], "little")
        for mid in range(1, 7)
    ]


class CDPClient:
    """Minimal synchronous Chrome DevTools Protocol client with event capture."""

    def __init__(self, ws_url: str) -> None:
        self.ws = ws_connect(ws_url, max_size=64 * 1024 * 1024, open_timeout=15)
        self._next_id = 1
        self.console_errors: list[dict] = []
        self.page_exceptions: list[dict] = []
        self.log_errors: list[dict] = []
        self.network_failed: list[dict] = []
        self.http_errors: list[dict] = []
        self.external_requests: list[dict] = []
        self.all_requests: list[dict] = []
        self._requests_by_id: dict[str, str] = {}

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass

    def _record_event(self, message: dict) -> None:
        method = message.get("method", "")
        params = message.get("params") or {}
        if method == "Runtime.consoleAPICalled":
            if params.get("type") == "error":
                args = []
                for arg in params.get("args", []):
                    if "value" in arg:
                        args.append(arg["value"])
                    elif "description" in arg:
                        args.append(arg["description"])
                    else:
                        args.append(str(arg))
                self.console_errors.append({
                    "type": params.get("type"),
                    "args": args,
                    "timestamp": params.get("timestamp"),
                })
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            exc = details.get("exception") or {}
            self.page_exceptions.append({
                "text": details.get("text", ""),
                "description": exc.get("description", ""),
                "url": details.get("url", ""),
                "lineNumber": details.get("lineNumber"),
                "columnNumber": details.get("columnNumber"),
            })
        elif method == "Log.entryAdded":
            entry = params.get("entry") or {}
            if entry.get("level") == "error":
                self.log_errors.append({
                    "source": entry.get("source", ""),
                    "level": entry.get("level", ""),
                    "text": entry.get("text", ""),
                    "url": entry.get("url", ""),
                })
        elif method == "Network.requestWillBeSent":
            req = params.get("request") or {}
            url = str(req.get("url", ""))
            req_id = str(params.get("requestId", ""))
            if req_id:
                self._requests_by_id[req_id] = url
            parsed = urllib.parse.urlsplit(url)
            self.all_requests.append({"url": url, "method": req.get("method", ""), "scheme": parsed.scheme})
            if parsed.scheme in ("http", "https", "ws", "wss"):
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    self.external_requests.append({
                        "url": url,
                        "host": parsed.hostname,
                        "method": req.get("method", ""),
                    })
        elif method == "Network.responseReceived":
            resp = params.get("response") or {}
            status = int(resp.get("status", 0))
            if status >= 400:
                self.http_errors.append({
                    "url": str(resp.get("url", "")),
                    "status": status,
                    "statusText": str(resp.get("statusText", "")),
                    "mimeType": str(resp.get("mimeType", "")),
                })
        elif method == "Network.loadingFailed":
            req_id = str(params.get("requestId", ""))
            self.network_failed.append({
                "requestId": req_id,
                "url": self._requests_by_id.get(req_id, ""),
                "errorText": str(params.get("errorText", "")),
                "canceled": bool(params.get("canceled", False)),
                "blockedReason": params.get("blockedReason"),
            })

    def send(self, method: str, params: dict | None = None, timeout: float = 20.0) -> dict:
        req_id = self._next_id
        self._next_id += 1
        payload = {"id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        self.ws.send(json.dumps(payload))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"CDP command {method} timed out after {timeout}s")
            raw = self.ws.recv(timeout=remaining)
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                return msg.get("result") or {}
            self._record_event(msg)

    def drain_events(self, duration: float = 0.08) -> None:
        deadline = time.monotonic() + duration
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                raw = self.ws.recv(timeout=min(remaining, 0.02))
            except TimeoutError:
                break
            msg = json.loads(raw)
            if "id" not in msg:
                self._record_event(msg)

    def eval(self, expression: str, *, await_promise: bool = False):
        res = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception evaluating expression: {res['exceptionDetails']}")
        return (res.get("result") or {}).get("value")

    def screenshot(self, output_path: Path) -> dict:
        result = self.send("Page.captureScreenshot", {"format": "png", "fromSurface": True})
        raw_png = base64.b64decode(result["data"])
        output_path.write_bytes(raw_png)
        with Image.open(output_path) as img:
            width, height = img.size
        return {
            "path": str(output_path.resolve()),
            "width": width,
            "height": height,
            "bytes": len(raw_png),
        }


def wait_until(predicate, *, timeout: float = 15.0, interval: float = 0.08, desc: str = "condition"):
    deadline = time.monotonic() + timeout
    last_val = None
    while time.monotonic() < deadline:
        last_val = predicate()
        if last_val:
            return last_val
        time.sleep(interval)
    raise TimeoutError(f"Timed out after {timeout}s waiting for: {desc} (last={last_val!r})")


def launch_chrome(tmp_profile: Path) -> tuple[subprocess.Popen, str]:
    cmd = [
        "/usr/bin/google-chrome",
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu-sandbox",
        "--enable-webgl",
        "--use-gl=angle",
        "--use-angle=gl-egl",
        "--ignore-gpu-blocklist",
        "--remote-debugging-port=0",
        f"--user-data-dir={tmp_profile}",
        "--window-size=1440,980",
        "about:blank",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    active_port_file = tmp_profile / "DevToolsActivePort"

    def read_port():
        if proc.poll() is not None:
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"Chrome exited early with code {proc.returncode}: {err}")
        if not active_port_file.is_file():
            return None
        lines = [ln.strip() for ln in active_port_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return int(lines[0]) if lines else None

    port = wait_until(read_port, timeout=15.0, interval=0.05, desc="DevToolsActivePort")

    def find_ws_url():
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2.0) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return None
        for target in targets:
            if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                return target["webSocketDebuggerUrl"]
        return None

    ws_url = wait_until(find_ws_url, timeout=15.0, interval=0.05, desc="Chrome page WebSocket URL")
    return proc, ws_url


def _classify_region_pixels(crop_img: Image.Image) -> dict:
    raw_bytes = crop_img.tobytes()
    total = len(raw_bytes) // 3
    non_bg = 0
    amber_ochre = 0
    dark_servo = 0
    steel_blue_ghost = 0
    teal_leader = 0
    unique_colors = set()
    luma_sum = 0.0
    luma_sq_sum = 0.0

    for idx in range(0, len(raw_bytes), 3):
        r = raw_bytes[idx]
        g = raw_bytes[idx + 1]
        b = raw_bytes[idx + 2]
        unique_colors.add((r, g, b))
        luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
        luma_sum += luma
        luma_sq_sum += luma * luma

        # Background is #e8edf2 (232,237,242), table is #f4f6f8 (244,246,248).
        is_bg_like = (
            (abs(r - 232) <= 10 and abs(g - 237) <= 10 and abs(b - 242) <= 10)
            or (abs(r - 244) <= 10 and abs(g - 246) <= 10 and abs(b - 248) <= 10)
        )
        if not is_bg_like:
            non_bg += 1

        # Warm ochre/amber 3D-printed follower links (#c8963e under lighting: warm R > G > B).
        if r > g + 8 and g > b + 12 and (r - b) >= 35 and r >= 80:
            amber_ochre += 1
        # Translucent steel-blue ghost (#1d4ed8 blended over light scene/table).
        elif b > r + 22 and b > g + 12 and b >= 95:
            steel_blue_ghost += 1
        # Slate-teal solid (#44797c) or translucent (#0f766e) 7.4V leader links.
        elif g > r + 18 and b > r + 18 and abs(g - b) <= 24 and g >= 58:
            teal_leader += 1
        # Machined dark graphite STS3215 servo housings (#252a32 under lighting).
        elif r < 95 and g < 100 and b < 110:
            dark_servo += 1

    mean_luma = luma_sum / total if total else 0.0
    var_luma = max(0.0, (luma_sq_sum / total - mean_luma * mean_luma) if total else 0.0)
    return {
        "total_pixels": total,
        "unique_rgb_colors": len(unique_colors),
        "luminance_mean": round(mean_luma, 2),
        "luminance_stddev": round(math.sqrt(var_luma), 2),
        "non_background_pixels": non_bg,
        "non_background_pct": round(100.0 * non_bg / total, 2) if total else 0.0,
        "amber_ochre_link_pixels": amber_ochre,
        "amber_ochre_link_pct": round(100.0 * amber_ochre / total, 2) if total else 0.0,
        "dark_servo_pixels": dark_servo,
        "dark_servo_pct": round(100.0 * dark_servo / total, 2) if total else 0.0,
        "steel_blue_ghost_pixels": steel_blue_ghost,
        "steel_blue_ghost_pct": round(100.0 * steel_blue_ghost / total, 2) if total else 0.0,
        "teal_leader_pixels": teal_leader,
        "teal_leader_pct": round(100.0 * teal_leader / total, 2) if total else 0.0,
    }


def analyze_viewer_pixels(png_path: Path, rect: dict) -> dict:
    with Image.open(png_path) as raw_img:
        img = raw_img.convert("RGB")
        w, h = img.size
        left = max(0, min(w - 1, int(round(rect["left"]))))
        top = max(0, min(h - 1, int(round(rect["top"]))))
        right = max(left + 1, min(w, int(round(rect["right"]))))
        bottom = max(top + 1, min(h, int(round(rect["bottom"]))))
        crop = img.crop((left, top, right, bottom))
        cw, ch = crop.size
        mid_x = max(1, cw // 2)
        full_stats = _classify_region_pixels(crop)
        left_stats = _classify_region_pixels(crop.crop((0, 0, mid_x, ch)))
        right_stats = _classify_region_pixels(crop.crop((mid_x, 0, cw, ch)))

    return {
        "crop_box": {"left": left, "top": top, "right": right, "bottom": bottom},
        "width": right - left,
        "height": bottom - top,
        **full_stats,
        "left_half": {
            "amber_ochre_link_pixels": left_stats["amber_ochre_link_pixels"],
            "dark_servo_pixels": left_stats["dark_servo_pixels"],
            "steel_blue_ghost_pixels": left_stats["steel_blue_ghost_pixels"],
            "teal_leader_pixels": left_stats["teal_leader_pixels"],
        },
        "right_half": {
            "amber_ochre_link_pixels": right_stats["amber_ochre_link_pixels"],
            "dark_servo_pixels": right_stats["dark_servo_pixels"],
            "steel_blue_ghost_pixels": right_stats["steel_blue_ghost_pixels"],
            "teal_leader_pixels": right_stats["teal_leader_pixels"],
        },
    }


def measure_desktop_layout(cdp) -> dict:
    """Read the real 1440x900 first-screen geometry: zero page scroll, canvas inside viewport."""
    return cdp.eval(
        "(() => {"
        " const de = document.documentElement;"
        " const body = document.body;"
        " const rect = document.getElementById('viewerHost').getBoundingClientRect();"
        " const axes = document.querySelector('.axes-panel');"
        " const right = document.querySelector('.bench-right');"
        " const panels = ['panelSerial','panelControl','panelRecord','panelLog'];"
        " return {"
        "   innerWidth: window.innerWidth, innerHeight: window.innerHeight,"
        "   docScrollHeight: de.scrollHeight, bodyScrollHeight: body.scrollHeight,"
        "   docScrollWidth: de.scrollWidth, bodyScrollWidth: body.scrollWidth,"
        "   bodyOverflowY: getComputedStyle(body).overflowY,"
        "   viewerTop: rect.top, viewerBottom: rect.bottom, viewerHeight: rect.height,"
        "   axesBottom: axes ? axes.getBoundingClientRect().bottom : null,"
        "   rightBottom: right ? right.getBoundingClientRect().bottom : null,"
        "   visiblePanels: panels.filter(id => { const el = document.getElementById(id);"
        "     return el && !el.hidden && el.getBoundingClientRect().height > 0; }),"
        " };"
        "})()"
    )


def main() -> int:
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    tmp_data_dir = tempfile.TemporaryDirectory(prefix="so101-qa-data-")
    tmp_chrome_dir = tempfile.TemporaryDirectory(prefix="so101-qa-chrome-")

    runtime = None
    server = None
    server_thread = None
    chrome_proc = None
    cdp = None

    follower_holder: dict = {"transport": None, "bus": None}
    leader_holder: dict = {"transport": None, "bus": None}

    def bus_factory(cfg, port=None, read_only=False):
        if read_only:
            transport = EmulatedSerial()
            transport.port = "COM18"
            set_emulated_pose(transport, LEADER_INIT_RAW, update_goal=True)
            bus = STSBus(transport, expected_ids(cfg), read_only=True, timeout=0.05, port="COM18")
            leader_holder["transport"] = transport
            leader_holder["bus"] = bus
            return bus
        transport = EmulatedSerial()
        transport.port = "COM17"
        set_emulated_pose(transport, FOLLOWER_INIT_RAW, update_goal=True)
        bus = STSBus(transport, expected_ids(cfg), read_only=False, timeout=0.05, port="COM17")
        follower_holder["transport"] = transport
        follower_holder["bus"] = bus
        return bus

    try:
        config = load_config(RELEASE_ROOT / "config.yaml")
        config["_root"] = str(Path(tmp_data_dir.name))
        config["calibration"]["follower_file"] = None
        config["motion"]["soft_limits"] = {name: [512, 3584] for name in JOINT_NAMES}

        with (
            patch.object(app_module, "discover_ports", lambda: [dict(row) for row in MOCK_PORTS]),
            patch.object(so101_serial, "discover_ports", lambda: [dict(row) for row in MOCK_PORTS]),
        ):
            runtime = app_module.Runtime(config=config, bus_factory=bus_factory, start_worker=True)
            server = app_module.make_server(runtime, port=0)
            server_port = server.server_address[1]
            server_thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.1},
                name="so101-qa-http",
                daemon=True,
            )
            server_thread.start()
            base_url = f"http://127.0.0.1:{server_port}/"
            print(f"[QA] Local server started at {base_url}")

            chrome_proc, ws_url = launch_chrome(Path(tmp_chrome_dir.name))
            print(f"[QA] Headless Chrome started (pid={chrome_proc.pid})")
            cdp = CDPClient(ws_url)

            # Enable CDP domains and focus emulation.
            cdp.send("Page.enable")
            cdp.send("Runtime.enable")
            cdp.send("Log.enable")
            cdp.send("Network.enable")
            cdp.send("Page.bringToFront")
            cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
            cdp.send(
                "Emulation.setDeviceMetricsOverride",
                {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            )

            report: dict = {
                "server_url": base_url,
                "stages": {},
                "telemetry_assertions": {},
                "pixel_checks": {},
                "diagnostics": {},
            }

            # -------------------------------------------------------- Stage 1
            print("[QA] Stage 1: Navigating and waiting for initial desktop WebGL render...")
            cdp.send("Page.navigate", {"url": base_url})

            def viewer_initial_ready():
                cdp.drain_events(0.05)
                dbg = cdp.eval("window.SO101Viewer ? window.SO101Viewer.getDebugState() : null")
                if not dbg:
                    return None
                if (
                    dbg.get("ready") is True
                    and dbg.get("webgl") is True
                    and dbg.get("meshesLoaded") == 13
                    and dbg.get("framesRendered", 0) >= 5
                ):
                    return dbg
                return None

            dbg1 = wait_until(viewer_initial_ready, timeout=25.0, interval=0.1, desc="initial WebGL ready + 13 STLs")
            # Wait until /api/ports populated COM17 & COM18 options too.
            wait_until(
                lambda: cdp.eval(
                    "Array.from(document.querySelectorAll('#portSelect option')).some(o => o.value === 'COM17')"
                    " && Array.from(document.querySelectorAll('#leaderPortSelect option')).some(o => o.value === 'COM18')"
                ),
                timeout=10.0,
                interval=0.1,
                desc="COM17 & COM18 options populated",
            )
            dbg1 = cdp.eval("window.SO101Viewer.getDebugState()")
            webgl_info = cdp.eval(
                """(() => {
                    const c = document.querySelector('#viewerHost canvas');
                    const gl = c && (c.getContext('webgl2') || c.getContext('webgl'));
                    if (!gl) return null;
                    const ext = gl.getExtension('WEBGL_debug_renderer_info');
                    return {
                        version: gl.getParameter(gl.VERSION),
                        vendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
                        renderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
                    };
                })()"""
            )
            report["webgl_context"] = webgl_info
            # 1440x900 桌面单屏：页面零纵向滚动，3D 画布完整落在首屏内。
            layout1 = measure_desktop_layout(cdp)
            report["desktop_layout"] = layout1
            assert layout1["innerWidth"] == 1440 and layout1["innerHeight"] == 900, (
                f"Unexpected desktop viewport: {layout1}"
            )
            assert layout1["docScrollHeight"] <= layout1["innerHeight"], (
                f"Desktop page must not scroll vertically (scrollHeight <= innerHeight): {layout1}"
            )
            assert layout1["bodyScrollHeight"] <= layout1["innerHeight"], (
                f"Desktop body must not scroll vertically: {layout1}"
            )
            assert layout1["viewerBottom"] <= layout1["innerHeight"], (
                f"3D canvas must fit inside the first screen: {layout1}"
            )
            assert layout1["viewerHeight"] > 200, f"3D canvas too short on desktop: {layout1}"
            assert layout1["axesBottom"] is not None and layout1["axesBottom"] <= layout1["innerHeight"], (
                f"Six-axis strip must fit inside first screen: {layout1}"
            )
            assert layout1["rightBottom"] is not None and layout1["rightBottom"] <= layout1["innerHeight"], (
                f"Right tab panel must fit inside first screen: {layout1}"
            )
            assert layout1["visiblePanels"] == ["panelSerial"], (
                f"Exactly one tab panel should be visible by default: {layout1}"
            )
            # 默认并排待机即显示两台 SO-101：左 7.4V 主臂 + 右 12V 从臂，无需先连接串口。
            assert dbg1["standbyActive"] is True, f"Expected standbyActive=True, got {dbg1}"
            assert dbg1["sideBySideActive"] is True, (
                f"Expected default side-by-side dual standby, got {dbg1}"
            )
            assert dbg1["leaderVisible"] is True and dbg1["followerVisible"] is True, (
                f"Both standby arms must be visible on first screen: {dbg1}"
            )
            assert dbg1["leaderBaseOffsetM"]["z"] > 0.2, (
                f"Expected leader at left bay z>0.2, got {dbg1['leaderBaseOffsetM']}"
            )
            assert dbg1["followerBaseOffsetM"]["z"] < -0.2, (
                f"Expected follower at right bay z<-0.2, got {dbg1['followerBaseOffsetM']}"
            )
            tcp1 = dbg1.get("tcpMm")
            assert (
                isinstance(tcp1, dict)
                and all(isinstance(tcp1.get(axis), (int, float)) and math.isfinite(tcp1[axis]) for axis in ("x", "y", "z"))
            ), f"Expected finite tcpMm, got {tcp1}"

            rect1 = cdp.eval("document.getElementById('viewerHost').getBoundingClientRect().toJSON()")
            shot1 = cdp.screenshot(SCREENSHOT_DIR / "01_initial_desktop.png")
            report["stages"]["01_initial_desktop"] = {
                "screenshot": shot1,
                "debug_state": dbg1,
                "viewer_rect": rect1,
                "dom_state": cdp.eval(
                    "({hasFocus: document.hasFocus(), hidden: document.hidden,"
                    " stlProgress: document.getElementById('stlProgress').textContent,"
                    " tcpReadout: document.getElementById('tcpReadout').textContent,"
                    " poseSource: document.getElementById('poseSourceLabel').textContent})"
                ),
            }
            print(f"[QA] Captured 01_initial_desktop.png ({shot1['width']}x{shot1['height']}, {shot1['bytes']}B)")

            # -------------------------------------------------------- Stage 2
            print("[QA] Stage 2: Connecting Follower COM17, Leader COM18, applying builtin_inspect + slider-0=2560...")
            cdp.eval(
                """(() => {
                    const sel = document.getElementById('portSelect');
                    sel.value = 'COM17';
                    sel.dispatchEvent(new Event('change', {bubbles: true}));
                    document.getElementById('connectBtn').click();
                })()"""
            )
            wait_until(
                lambda: runtime.status()["connected"] is True
                and bool((cdp.eval("window.SO101Viewer.getDebugState()") or {}).get("liveRaw")),
                timeout=10.0,
                interval=0.1,
                desc="follower COM17 connected",
            )

            cdp.eval(
                """(() => {
                    const sel = document.getElementById('leaderPortSelect');
                    sel.value = 'COM18';
                    sel.dispatchEvent(new Event('change', {bubbles: true}));
                    document.getElementById('leaderConnectBtn').click();
                })()"""
            )
            wait_until(
                lambda: runtime.status()["leader"]["connected"] is True
                and bool((cdp.eval("window.SO101Viewer.getDebugState()") or {}).get("leaderRaw")),
                timeout=10.0,
                interval=0.1,
                desc="leader COM18 connected",
            )

            # Click preset builtin_inspect and move #slider-0 to 2560.
            wait_until(
                lambda: cdp.eval("!!document.querySelector('#presetButtons button[data-preset-id=\"builtin_inspect\"]')"),
                timeout=5.0,
                interval=0.1,
                desc="builtin_inspect preset button rendered",
            )
            cdp.eval(
                """(() => {
                    const btn = document.querySelector('#presetButtons button[data-preset-id="builtin_inspect"]');
                    btn.click();
                    const s0 = document.getElementById('slider-0');
                    s0.value = '2560';
                    s0.dispatchEvent(new Event('input', {bubbles: true}));
                })()"""
            )

            frames_before_2 = int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered"))
            wait_until(
                lambda: (
                    cdp.drain_events(0.03),
                    int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered")) >= frames_before_2 + 8,
                )[1],
                timeout=10.0,
                interval=0.06,
                desc=">= 8 animation frames after dual-arm + ghost pose",
            )
            dbg2 = cdp.eval("window.SO101Viewer.getDebugState()")
            assert dbg2["standbyActive"] is False, f"Expected standbyActive=False when connected, got {dbg2}"
            assert dbg2["layoutMode"] == "side_by_side", f"Expected layoutMode=side_by_side, got {dbg2}"
            assert dbg2["sideBySideActive"] is True, f"Expected sideBySideActive=True when leader mounted, got {dbg2}"
            assert dbg2["leaderBaseOffsetM"]["z"] > 0.2, f"Expected leader base z > 0.2, got {dbg2['leaderBaseOffsetM']}"
            assert dbg2["followerBaseOffsetM"]["z"] < -0.2, f"Expected follower base z < -0.2, got {dbg2['followerBaseOffsetM']}"
            assert dbg2["ghostBaseOffsetM"]["z"] == dbg2["followerBaseOffsetM"]["z"], (
                f"Expected ghost anchored on follower bay: ghost={dbg2['ghostBaseOffsetM']}, follower={dbg2['followerBaseOffsetM']}"
            )
            assert dbg2["liveRaw"] == FOLLOWER_INIT_RAW, f"Unexpected liveRaw: {dbg2['liveRaw']}"
            assert dbg2["leaderRaw"] == LEADER_INIT_RAW, f"Unexpected leaderRaw: {dbg2['leaderRaw']}"
            assert dbg2["ghostRaw"] == [2560, 2320, 1780, 1920, 2048, 2300], f"Unexpected ghostRaw: {dbg2['ghostRaw']}"
            assert dbg2["ghostVisible"] is True

            layout2 = measure_desktop_layout(cdp)
            assert layout2["docScrollHeight"] <= layout2["innerHeight"], (
                f"Desktop page must stay zero-scroll after connecting both arms: {layout2}"
            )
            assert layout2["viewerBottom"] <= layout2["innerHeight"], (
                f"3D canvas must remain inside first screen after connecting: {layout2}"
            )
            rect2 = cdp.eval("document.getElementById('viewerHost').getBoundingClientRect().toJSON()")
            shot2 = cdp.screenshot(SCREENSHOT_DIR / "02_dual_arm_3d_ghost.png")
            report["stages"]["02_dual_arm_3d_ghost"] = {
                "screenshot": shot2,
                "debug_state": dbg2,
                "viewer_rect": rect2,
                "dom_state": {
                    "layoutModeLabel": cdp.eval("document.getElementById('layoutModeLabel').textContent"),
                },
                "server_status_summary": {
                    "connected": runtime.status()["connected"],
                    "port": runtime.status()["port"],
                    "leader_connected": runtime.status()["leader"]["connected"],
                    "leader_port": runtime.status()["leader"]["port"],
                    "mode": runtime.status()["mode"],
                    "motion_ready": runtime.status()["motion_ready"],
                },
            }
            print(f"[QA] Captured 02_dual_arm_3d_ghost.png ({shot2['width']}x{shot2['height']}, {shot2['bytes']}B)")

            # -------------------------------------------------------- Stage 2b
            print("[QA] Stage 2b: Switching to overlay layout, verifying coaxial bases & TCP invariance...")
            tcp_side_by_side = dbg2["tcpMm"]
            cdp.eval("document.getElementById('layoutOverlayBtn').click()")
            frames_before_2b = int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered"))
            wait_until(
                lambda: (
                    cdp.drain_events(0.03),
                    cdp.eval("window.SO101Viewer.getDebugState().sideBySideActive === false")
                    and int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered")) >= frames_before_2b + 8,
                )[1],
                timeout=10.0,
                interval=0.06,
                desc="overlay layout settled + >= 8 frames",
            )
            dbg2b = cdp.eval("window.SO101Viewer.getDebugState()")
            assert dbg2b["layoutMode"] == "overlay", f"Expected layoutMode=overlay, got {dbg2b}"
            assert dbg2b["sideBySideActive"] is False, f"Expected sideBySideActive=False in overlay, got {dbg2b}"
            assert dbg2b["leaderBaseOffsetM"]["z"] == 0.0, f"Expected overlay leader z=0.0, got {dbg2b['leaderBaseOffsetM']}"
            assert dbg2b["followerBaseOffsetM"]["z"] == 0.0, f"Expected overlay follower z=0.0, got {dbg2b['followerBaseOffsetM']}"
            assert dbg2b["ghostBaseOffsetM"]["z"] == 0.0, f"Expected overlay ghost z=0.0, got {dbg2b['ghostBaseOffsetM']}"
            tcp_overlay = dbg2b["tcpMm"]
            for axis in ("x", "y", "z"):
                drift = abs(float(tcp_overlay[axis]) - float(tcp_side_by_side[axis]))
                assert drift <= 0.5, (
                    f"TCP {axis} drifted by {drift:.3f}mm between side_by_side ({tcp_side_by_side}) and overlay ({tcp_overlay})"
                )
            rect2b = cdp.eval("document.getElementById('viewerHost').getBoundingClientRect().toJSON()")
            shot2b = cdp.screenshot(SCREENSHOT_DIR / "02b_dual_arm_overlay.png")
            report["stages"]["02b_dual_arm_overlay"] = {
                "screenshot": shot2b,
                "debug_state": dbg2b,
                "viewer_rect": rect2b,
                "dom_state": {
                    "layoutModeLabel": cdp.eval("document.getElementById('layoutModeLabel').textContent"),
                },
                "tcp_drift_mm": {
                    axis: round(abs(float(tcp_overlay[axis]) - float(tcp_side_by_side[axis])), 4)
                    for axis in ("x", "y", "z")
                },
            }
            print(f"[QA] Captured 02b_dual_arm_overlay.png ({shot2b['width']}x{shot2b['height']}, {shot2b['bytes']}B)")

            # Switch back to default side-by-side layout before Stage 3.
            cdp.eval("document.getElementById('layoutSideBySideBtn').click()")
            frames_before_2_restore = int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered"))
            wait_until(
                lambda: (
                    cdp.drain_events(0.03),
                    cdp.eval("window.SO101Viewer.getDebugState().sideBySideActive === true")
                    and int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered")) >= frames_before_2_restore + 8,
                )[1],
                timeout=10.0,
                interval=0.06,
                desc="restored side_by_side layout + >= 8 frames",
            )

            # -------------------------------------------------------- Stage 3
            print("[QA] Stage 3: Arming Follower, enabling teleop follow, and moving Leader smoothly...")
            cdp.send("Page.bringToFront")
            cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
            has_focus = cdp.eval("document.hasFocus() && !document.hidden")
            assert has_focus is True, f"Expected focused visible page before arming, got {has_focus}"

            cdp.eval(
                """(() => {
                    const cb = document.getElementById('armConfirm');
                    cb.checked = true;
                    cb.dispatchEvent(new Event('change', {bubbles: true}));
                })()"""
            )
            wait_until(
                lambda: cdp.eval("document.getElementById('armBtn').disabled === false"),
                timeout=5.0,
                interval=0.05,
                desc="#armBtn enabled",
            )
            cdp.eval("document.getElementById('armBtn').click()")
            wait_until(
                lambda: runtime.status()["armed"] is True
                and cdp.eval("document.getElementById('teleopFollowToggle').disabled === false"),
                timeout=10.0,
                interval=0.05,
                desc="armed=True and #teleopFollowToggle enabled",
            )

            follower_transport = follower_holder["transport"]
            leader_transport = leader_holder["transport"]
            leader_bus = leader_holder["bus"]
            assert follower_transport is not None and leader_transport is not None and leader_bus is not None

            goal_writes_before_follow = count_goal_writes(follower_transport)
            follower_pose_before_follow = read_present_raw(follower_transport)

            cdp.eval(
                """(() => {
                    const t = document.getElementById('teleopFollowToggle');
                    t.checked = true;
                    t.dispatchEvent(new Event('change', {bubbles: true}));
                })()"""
            )
            wait_until(
                lambda: runtime.status()["teleop"]["follow_enabled"] is True
                and runtime.status()["mode"] == "following",
                timeout=10.0,
                interval=0.05,
                desc="teleop.follow_enabled=True and mode=following",
            )

            # Smoothly move emulated Leader (+180 on pan, -140 on lift) over ~1.2s (24 steps x 50ms).
            steps = 24
            step_dt = 0.05
            for idx in range(1, steps + 1):
                frac = idx / steps
                pan_raw = int(round(LEADER_INIT_RAW[0] + 180 * frac))
                lift_raw = int(round(LEADER_INIT_RAW[1] - 140 * frac))
                with leader_bus.lock:
                    leader_transport.memory[1][ADDR_PRESENT_POSITION:ADDR_PRESENT_POSITION + 2] = pan_raw.to_bytes(2, "little")
                    leader_transport.memory[2][ADDR_PRESENT_POSITION:ADDR_PRESENT_POSITION + 2] = lift_raw.to_bytes(2, "little")
                cdp.drain_events(0.01)
                time.sleep(step_dt)

            # Give the 20Hz loop & 500ms UI poll a short settle window while staying armed & following.
            for _ in range(12):
                cdp.drain_events(0.02)
                time.sleep(0.04)

            st3 = runtime.status()
            goal_writes_after_follow = count_goal_writes(follower_transport)
            goal_writes_during_follow = goal_writes_after_follow - goal_writes_before_follow
            follower_pose_after_follow = read_present_raw(follower_transport)
            leader_pose_after_follow = read_present_raw(leader_transport)
            follower_torques_stage3 = read_torques(follower_transport)
            leader_writes_stage3 = len(leader_transport.writes)

            assert st3["armed"] is True, f"Expected still armed during follow, got {st3}"
            assert st3["teleop"]["follow_enabled"] is True, f"Expected follow_enabled=True, got {st3}"
            assert st3["mode"] == "following", f"Expected mode=following, got {st3['mode']}"
            assert follower_torques_stage3 == [1, 1, 1, 1, 1, 1], f"Expected all torques 1 during follow, got {follower_torques_stage3}"
            assert leader_writes_stage3 == 0, f"Leader transport MUST have 0 writes, got {leader_writes_stage3}"
            assert goal_writes_during_follow > 0, (
                f"Expected follower goal writes > 0 during follow, got {goal_writes_during_follow}"
            )
            assert follower_pose_after_follow != follower_pose_before_follow, (
                f"Expected follower pose to move during follow: before={follower_pose_before_follow}, after={follower_pose_after_follow}"
            )

            dbg3 = cdp.eval("window.SO101Viewer.getDebugState()")
            assert dbg3["sideBySideActive"] is True, f"Expected sideBySideActive=True during Stage 3, got {dbg3}"
            assert dbg3["leaderBaseOffsetM"]["z"] > 0.2, f"Expected Stage 3 leader z > 0.2, got {dbg3['leaderBaseOffsetM']}"
            assert dbg3["followerBaseOffsetM"]["z"] < -0.2, f"Expected Stage 3 follower z < -0.2, got {dbg3['followerBaseOffsetM']}"
            rect3 = cdp.eval("document.getElementById('viewerHost').getBoundingClientRect().toJSON()")
            shot3 = cdp.screenshot(SCREENSHOT_DIR / "03_armed_following.png")
            report["stages"]["03_armed_following"] = {
                "screenshot": shot3,
                "debug_state": dbg3,
                "viewer_rect": rect3,
                "server_status_summary": {
                    "armed": st3["armed"],
                    "mode": st3["mode"],
                    "estop_latched": st3["estop_latched"],
                    "follow_enabled": st3["teleop"]["follow_enabled"],
                    "follower_pose_before": follower_pose_before_follow,
                    "follower_pose_after": follower_pose_after_follow,
                    "leader_pose_after": leader_pose_after_follow,
                    "follower_torques": follower_torques_stage3,
                },
            }
            print(
                f"[QA] Captured 03_armed_following.png (follower moved {follower_pose_before_follow[:2]} -> "
                f"{follower_pose_after_follow[:2]}, goal_writes_during_follow={goal_writes_during_follow}, leader_writes=0)"
            )

            # -------------------------------------------------------- Stage 4
            st_pre_estop = runtime.status()
            assert st_pre_estop["armed"] is True and st_pre_estop["teleop"]["follow_enabled"] is True and st_pre_estop["estop_latched"] is False, (
                f"Must still be actively armed & following right before pressing Escape! Got: {st_pre_estop}"
            )
            print("[QA] Stage 4: Sending real Escape key via CDP Input.dispatchKeyEvent...")
            cdp.send(
                "Input.dispatchKeyEvent",
                {
                    "type": "rawKeyDown",
                    "key": "Escape",
                    "code": "Escape",
                    "windowsVirtualKeyCode": 27,
                    "nativeVirtualKeyCode": 27,
                },
            )
            cdp.send(
                "Input.dispatchKeyEvent",
                {
                    "type": "keyUp",
                    "key": "Escape",
                    "code": "Escape",
                    "windowsVirtualKeyCode": 27,
                    "nativeVirtualKeyCode": 27,
                },
            )

            def estop_settled():
                cdp.drain_events(0.03)
                st = runtime.status()
                notice_visible = cdp.eval("document.getElementById('estopNotice').hidden === false")
                return (
                    st["estop_latched"] is True
                    and st["armed"] is False
                    and st["teleop"]["follow_enabled"] is False
                    and notice_visible is True
                    and all(t == 0 for t in read_torques(follower_transport))
                )

            wait_until(estop_settled, timeout=10.0, interval=0.05, desc="E-stop latched + notice visible + torques 0")
            frames_before_4 = int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered"))
            wait_until(
                lambda: (
                    cdp.drain_events(0.03),
                    int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered")) >= frames_before_4 + 4,
                )[1],
                timeout=5.0,
                interval=0.05,
                desc="frames after E-stop",
            )

            st4 = runtime.status()
            torques_after_estop = read_torques(follower_transport)
            leader_writes_after_estop = len(leader_transport.writes)
            assert torques_after_estop == [0, 0, 0, 0, 0, 0], f"Expected all torques 0, got {torques_after_estop}"
            assert leader_writes_after_estop == 0, f"Leader transport MUST have 0 writes, got {leader_writes_after_estop}"

            dbg4 = cdp.eval("window.SO101Viewer.getDebugState()")
            rect4 = cdp.eval("document.getElementById('viewerHost').getBoundingClientRect().toJSON()")
            shot4 = cdp.screenshot(SCREENSHOT_DIR / "04_estop_latched.png")
            report["stages"]["04_estop_latched"] = {
                "screenshot": shot4,
                "debug_state": dbg4,
                "viewer_rect": rect4,
                "server_status_summary": {
                    "armed": st4["armed"],
                    "mode": st4["mode"],
                    "estop_latched": st4["estop_latched"],
                    "follow_enabled": st4["teleop"]["follow_enabled"],
                    "last_unload_verified": st4["last_unload_verified"],
                    "follower_torques": torques_after_estop,
                    "estopNotice_visible": cdp.eval("document.getElementById('estopNotice').hidden === false"),
                },
            }
            print(f"[QA] Captured 04_estop_latched.png (torques={torques_after_estop}, unload_verified={st4['last_unload_verified']})")

            # -------------------------------------------------------- Stage 5
            print("[QA] Stage 5: Switching to 430x932 responsive narrow mobile viewport...")
            cdp.send(
                "Emulation.setDeviceMetricsOverride",
                {"width": 430, "height": 932, "deviceScaleFactor": 1, "mobile": True},
            )
            cdp.eval("window.scrollTo(0, 0)")
            frames_before_5 = int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered"))
            time.sleep(0.45)
            cdp.drain_events(0.08)
            wait_until(
                lambda: int(cdp.eval("window.SO101Viewer.getDebugState().framesRendered")) >= frames_before_5 + 4,
                timeout=5.0,
                interval=0.05,
                desc="frames after narrow resize",
            )
            dbg5 = cdp.eval("window.SO101Viewer.getDebugState()")
            rect5 = cdp.eval("document.getElementById('viewerHost').getBoundingClientRect().toJSON()")
            layout5 = cdp.eval(
                "({innerWidth: window.innerWidth, innerHeight: window.innerHeight,"
                " scrollWidth: document.documentElement.scrollWidth,"
                " canvasWidth: document.querySelector('#viewerHost canvas')?.clientWidth || 0,"
                " canvasHeight: document.querySelector('#viewerHost canvas')?.clientHeight || 0})"
            )
            shot5 = cdp.screenshot(SCREENSHOT_DIR / "05_responsive_narrow.png")
            report["stages"]["05_responsive_narrow"] = {
                "screenshot": shot5,
                "debug_state": dbg5,
                "viewer_rect": rect5,
                "layout": layout5,
            }
            print(f"[QA] Captured 05_responsive_narrow.png ({shot5['width']}x{shot5['height']}, layout={layout5})")

            # Drain any trailing CDP events before summarizing and analyzing pixels offline.
            cdp.drain_events(0.2)

            pix1 = analyze_viewer_pixels(SCREENSHOT_DIR / "01_initial_desktop.png", rect1)
            pix2 = analyze_viewer_pixels(SCREENSHOT_DIR / "02_dual_arm_3d_ghost.png", rect2)
            pix2b = analyze_viewer_pixels(SCREENSHOT_DIR / "02b_dual_arm_overlay.png", rect2b)
            pix3 = analyze_viewer_pixels(SCREENSHOT_DIR / "03_armed_following.png", rect3)
            pix5 = analyze_viewer_pixels(SCREENSHOT_DIR / "05_responsive_narrow.png", rect5)
            report["pixel_checks"] = {
                "01_initial_desktop": pix1,
                "02_dual_arm_3d_ghost": pix2,
                "02b_dual_arm_overlay": pix2b,
                "03_armed_following": pix3,
                "05_responsive_narrow": pix5,
            }

            report["telemetry_assertions"] = {
                "leader_writes_count": len(leader_transport.writes),
                "follower_goal_writes_total": count_goal_writes(follower_transport),
                "follower_goal_writes_before_follow": goal_writes_before_follow,
                "follower_goal_writes_during_follow": goal_writes_during_follow,
                "follower_torques_after_estop": torques_after_estop,
                "follower_eeprom_unchanged": {
                    str(mid): bytes(follower_transport.memory[mid][:40]) == follower_transport.eeprom_before[mid]
                    for mid in range(1, 7)
                },
                "leader_eeprom_unchanged": {
                    str(mid): bytes(leader_transport.memory[mid][:40]) == leader_transport.eeprom_before[mid]
                    for mid in range(1, 7)
                },
            }

            non_favicon_http_errors = [
                e for e in cdp.http_errors if not urllib.parse.urlsplit(e["url"]).path.endswith("/favicon.ico")
            ]
            non_favicon_log_errors = [
                e for e in cdp.log_errors if not urllib.parse.urlsplit(e["url"]).path.endswith("/favicon.ico")
            ]
            report["diagnostics"] = {
                "console_error_count": len(cdp.console_errors),
                "console_errors": cdp.console_errors,
                "page_exception_count": len(cdp.page_exceptions),
                "page_exceptions": cdp.page_exceptions,
                "log_error_count": len(cdp.log_errors),
                "non_favicon_log_error_count": len(non_favicon_log_errors),
                "log_errors": cdp.log_errors,
                "network_loading_failed_count": len(cdp.network_failed),
                "network_loading_failed": cdp.network_failed,
                "http_error_count": len(cdp.http_errors),
                "http_errors": cdp.http_errors,
                "non_favicon_http_error_count": len(non_favicon_http_errors),
                "external_host_request_count": len(cdp.external_requests),
                "external_host_requests": cdp.external_requests,
                "total_network_requests": len(cdp.all_requests),
            }

            report_path = SCREENSHOT_DIR / "acceptance_report.json"
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"[QA] Wrote {report_path}")

            # Objective pixel sanity assertions on 01, 02 (left/right side-by-side bays), 02b and 03.
            assert pix1["amber_ochre_link_pixels"] > 500, f"Stage 1 missing amber/ochre robot links: {pix1}"
            assert pix1["dark_servo_pixels"] > 200, f"Stage 1 missing dark servo housings: {pix1}"
            # 首屏可见双臂：左半区 teal 主臂，右半区 ochre 从臂。
            assert pix1["teal_leader_pixels"] > 200, f"Stage 1 missing teal leader arm: {pix1}"
            assert pix1["left_half"]["teal_leader_pixels"] > 200, f"Stage 1 left half missing leader arm: {pix1['left_half']}"
            assert pix1["right_half"]["amber_ochre_link_pixels"] > 300, f"Stage 1 right half missing follower arm: {pix1['right_half']}"
            assert pix2["amber_ochre_link_pixels"] > 500, f"Stage 2 missing amber/ochre follower links: {pix2}"
            assert pix2["dark_servo_pixels"] > 200, f"Stage 2 missing dark servo housings: {pix2}"
            assert pix2["steel_blue_ghost_pixels"] > 200, f"Stage 2 missing steel-blue target ghost: {pix2}"
            assert pix2["teal_leader_pixels"] > 200, f"Stage 2 missing teal leader arm: {pix2}"
            assert pix2["left_half"]["teal_leader_pixels"] > 200, f"Stage 2 left half missing solid teal leader arm: {pix2['left_half']}"
            assert pix2["left_half"]["dark_servo_pixels"] > 80, f"Stage 2 left half missing leader dark servos: {pix2['left_half']}"
            assert pix2["right_half"]["amber_ochre_link_pixels"] > 400, f"Stage 2 right half missing ochre follower arm: {pix2['right_half']}"
            assert pix2["right_half"]["steel_blue_ghost_pixels"] > 150, f"Stage 2 right half missing steel-blue ghost: {pix2['right_half']}"
            assert pix2b["amber_ochre_link_pixels"] > 500, f"Stage 2b overlay missing ochre follower links: {pix2b}"
            assert pix2b["teal_leader_pixels"] > 150, f"Stage 2b overlay missing translucent teal leader: {pix2b}"
            assert pix3["left_half"]["teal_leader_pixels"] > 200, f"Stage 3 left half missing solid teal leader arm: {pix3['left_half']}"
            assert pix3["right_half"]["amber_ochre_link_pixels"] > 400, f"Stage 3 right half missing ochre follower arm: {pix3['right_half']}"
            assert len(cdp.external_requests) == 0, f"External requests detected: {cdp.external_requests}"
            assert len(cdp.page_exceptions) == 0, f"Page exceptions detected: {cdp.page_exceptions}"
            assert len(cdp.console_errors) == 0, f"Console errors detected: {cdp.console_errors}"
            assert len(non_favicon_http_errors) == 0, f"Non-favicon HTTP errors detected: {non_favicon_http_errors}"

            print("[QA] ALL ACCEPTANCE ASSERTIONS PASSED!")
            return 0
    finally:
        if cdp is not None:
            cdp.close()
        if chrome_proc is not None:
            try:
                chrome_proc.terminate()
                chrome_proc.wait(timeout=5)
            except Exception:
                try:
                    chrome_proc.kill()
                    chrome_proc.wait(timeout=3)
                except Exception:
                    pass
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
        if runtime is not None:
            try:
                runtime.close()
            except Exception:
                pass
        if server_thread is not None and server_thread.is_alive():
            server_thread.join(timeout=2)
        tmp_data_dir.cleanup()
        shutil.rmtree(tmp_chrome_dir.name, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
