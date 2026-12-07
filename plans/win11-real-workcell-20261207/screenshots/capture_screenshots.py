#!/usr/bin/env python3
"""Headless Chromium HD Screenshot Acceptance Suite for Win11 Real Workcell.

Starts an in-process release_win11/app.py server with emulated 12V follower
(COM17) and 7.4V read-only leader (COM18) STS buses plus real discover_ports()
backed by mocked list_ports.comports() containing both USB COMs and noisy
legacy /dev/ttyS0..ttyS3 ports. Drives real Chromium over CDP to capture 8 HD
screenshots and verify all layout, WebGL, persistence, POV, TCP trail, raycast,
UVC camera dock add/scroll/delete/collapse/reset, and zero-error invariants.
"""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from serial.tools import list_ports

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
RELEASE_ROOT = REPO_ROOT / "release_win11"
TESTS_ROOT = REPO_ROOT / "tests_win11"
TWIN_CAPTURE = (
    REPO_ROOT / "plans" / "win11-digital-twin-20261206" / "screenshots" / "capture_screenshots.py"
)

for entry in (str(RELEASE_ROOT), str(TESTS_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import app as app_module  # noqa: E402
from so101_serial import (  # noqa: E402
    ADDR_GOAL_POSITION,
    ADDR_PRESENT_POSITION,
    JOINT_NAMES,
    STSBus,
    expected_ids,
    load_config,
)
from test_regressions import EmulatedSerial  # noqa: E402

spec = importlib.util.spec_from_file_location("twin_capture", TWIN_CAPTURE)
twin_capture = importlib.util.module_from_spec(spec)
assert spec is not None and spec.loader is not None
spec.loader.exec_module(twin_capture)

CDPClient = twin_capture.CDPClient
launch_chrome = twin_capture.launch_chrome
wait_until = twin_capture.wait_until

EXPECTED_AXIS_TITLES = ["底座", "肩部", "肘部", "腕俯仰", "腕旋转", "夹爪"]
LAYOUT_STORAGE_KEY = "so101_win11_workcell_layout_v1"
CAMERA_STORAGE_KEY = "so101_win11_cameras_v1"

FOLLOWER_POSE_SEQUENCE = [
    [2320, 1860, 2320, 1920, 2200, 2380],
    [2160, 1980, 2180, 1980, 2140, 2320],
    [1980, 2140, 2000, 2060, 2080, 2240],
    [1800, 2240, 1860, 2140, 2000, 2180],
    [1680, 2080, 2040, 2020, 1960, 2120],
    [1860, 1940, 2220, 1920, 2048, 2260],
]
LEADER_INIT_RAW = [1820, 2220, 1860, 2120, 1920, 2080]


def make_mock_comports() -> list[SimpleNamespace]:
    """Mock pyserial comports() output with noisy ttyS* ahead of USB COMs."""
    return [
        SimpleNamespace(
            device=f"/dev/ttyS{idx}",
            description="n/a",
            hwid="n/a",
            vid=None,
            pid=None,
            serial_number=None,
            location=None,
        )
        for idx in range(4)
    ] + [
        SimpleNamespace(
            device="COM18",
            description="FTDI USB Serial Port (COM18)",
            hwid="USB VID:PID=0403:6001 SER=SO101L18",
            vid=0x0403,
            pid=0x6001,
            serial_number="SO101L18",
            location="1-2",
        ),
        SimpleNamespace(
            device="COM17",
            description="USB-SERIAL CH340 (COM17)",
            hwid="USB VID:PID=1A86:7523 SER=SO101F17",
            vid=0x1A86,
            pid=0x7523,
            serial_number="SO101F17",
            location="1-1",
        ),
    ]


def set_emulated_pose(transport: EmulatedSerial, raw6: list[int], *, update_goal: bool = True) -> None:
    for mid, raw in enumerate(raw6, start=1):
        encoded = int(raw).to_bytes(2, "little")
        transport.memory[mid][ADDR_PRESENT_POSITION : ADDR_PRESENT_POSITION + 2] = encoded
        if update_goal:
            transport.memory[mid][ADDR_GOAL_POSITION : ADDR_GOAL_POSITION + 2] = encoded


def wait_frames(cdp: CDPClient, delta: int = 6, timeout: float = 12.0) -> int:
    start_frames = int(cdp.eval("window.SO101Viewer ? window.SO101Viewer.getDebugState().framesRendered : 0") or 0)

    def _reached():
        cdp.drain_events(0.03)
        cur = int(cdp.eval("window.SO101Viewer ? window.SO101Viewer.getDebugState().framesRendered : 0") or 0)
        return cur if cur >= start_frames + delta else None

    return int(wait_until(_reached, timeout=timeout, interval=0.05, desc=f"+{delta} WebGL frames"))


def measure_layout_and_cards(cdp: CDPClient) -> dict:
    return cdp.eval(
        """(() => {
            const de = document.documentElement;
            const body = document.body;
            const viewer = document.getElementById('viewerHost').getBoundingClientRect();
            const axes = document.querySelector('.axes-panel').getBoundingClientRect();
            const right = document.querySelector('.bench-right').getBoundingClientRect();
            const tabs = Array.from(document.querySelectorAll('.tab-btn')).map(b => {
                const r = b.getBoundingClientRect();
                const range = document.createRange();
                range.selectNodeContents(b);
                return {
                    id: b.id,
                    text: b.textContent.trim(),
                    active: b.classList.contains('active'),
                    height: Math.round(r.height * 100) / 100,
                    width: Math.round(r.width * 100) / 100,
                    lineRects: range.getClientRects().length,
                    scrollWidth: b.scrollWidth,
                    clientWidth: b.clientWidth,
                };
            });
            const telemetryEl = document.getElementById('telemetryBar');
            const telemetryRect = telemetryEl ? telemetryEl.getBoundingClientRect() : null;
            const telemetryItems = telemetryEl
                ? Array.from(telemetryEl.querySelectorAll('.telemetry-item')).map(item => {
                    const ir = item.getBoundingClientRect();
                    return {
                        text: item.textContent.trim(),
                        right: Math.round(ir.right * 100) / 100,
                        scrollWidth: item.scrollWidth,
                        clientWidth: item.clientWidth,
                    };
                })
                : [];
            const telemetry = telemetryEl ? {
                scrollWidth: telemetryEl.scrollWidth,
                clientWidth: telemetryEl.clientWidth,
                rectRight: Math.round(telemetryRect.right * 100) / 100,
                maxItemRight: telemetryItems.length ? Math.max(...telemetryItems.map(i => i.right)) : 0,
                items: telemetryItems,
            } : null;
            const cards = [];
            for (let i = 0; i < 6; i += 1) {
                const card = document.getElementById('joint-card-' + i);
                const h3 = card ? card.querySelector('h3') : null;
                let lineRects = 0;
                if (h3) {
                    const range = document.createRange();
                    range.selectNodeContents(h3);
                    lineRects = range.getClientRects().length;
                }
                const rect = h3 ? h3.getBoundingClientRect() : null;
                cards.push({
                    index: i,
                    text: h3 ? h3.textContent.trim() : null,
                    lineRects,
                    height: rect ? Math.round(rect.height * 100) / 100 : null,
                    width: rect ? Math.round(rect.width * 100) / 100 : null,
                    scrollWidth: h3 ? h3.scrollWidth : null,
                    clientWidth: h3 ? h3.clientWidth : null,
                    hovered: card ? card.classList.contains('is-hovered') : false,
                    selected: card ? card.classList.contains('is-selected') : false,
                    rawText: document.getElementById('joint-raw-' + i)?.textContent?.trim() || '',
                    degText: document.getElementById('joint-deg-' + i)?.textContent?.trim() || '',
                    leaderHidden: !!document.getElementById('joint-leader-' + i)?.hidden,
                    leaderText: document.getElementById('joint-leader-' + i)?.textContent?.trim() || '',
                });
            }
            const dockEl = document.getElementById('cameraDock');
            const dockRect = dockEl ? dockEl.getBoundingClientRect() : null;
            const cardListEl = document.getElementById('cameraCardList');
            const camCards = cardListEl ? Array.from(cardListEl.querySelectorAll('.camera-card')) : [];
            const camStages = camCards.map(card => {
                const st = card.querySelector('.uvc-stage');
                const sr = st ? st.getBoundingClientRect() : {width: 0, height: 0};
                return {
                    cardId: card.id || '',
                    cameraId: card.dataset ? (card.dataset.cameraId || '') : '',
                    width: Math.round(sr.width * 100) / 100,
                    height: Math.round(sr.height * 100) / 100,
                    aspectRatio: sr.height > 0 ? Math.round((sr.width / sr.height) * 1000) / 1000 : 0,
                };
            });
            const cameraDock = dockEl ? {
                hidden: !!dockEl.hidden,
                left: Math.round(dockRect.left * 100) / 100,
                right: Math.round(dockRect.right * 100) / 100,
                top: Math.round(dockRect.top * 100) / 100,
                bottom: Math.round(dockRect.bottom * 100) / 100,
                width: Math.round(dockRect.width * 100) / 100,
                height: Math.round(dockRect.height * 100) / 100,
                cardCount: camCards.length,
                listScrollHeight: cardListEl ? cardListEl.scrollHeight : 0,
                listClientHeight: cardListEl ? cardListEl.clientHeight : 0,
                listScrollTop: cardListEl ? Math.round(cardListEl.scrollTop * 100) / 100 : 0,
                toggleBtnText: document.getElementById('cameraDockToggleBtn')?.textContent?.trim() || '',
                countBadgeText: document.getElementById('cameraCountBadge')?.textContent?.trim() || '',
                stages: camStages,
            } : null;
            return {
                innerWidth: window.innerWidth,
                innerHeight: window.innerHeight,
                docScrollHeight: de.scrollHeight,
                bodyScrollHeight: body.scrollHeight,
                docScrollWidth: de.scrollWidth,
                bodyScrollWidth: body.scrollWidth,
                viewerRect: {
                    left: Math.round(viewer.left * 100) / 100,
                    top: Math.round(viewer.top * 100) / 100,
                    right: Math.round(viewer.right * 100) / 100,
                    bottom: Math.round(viewer.bottom * 100) / 100,
                    width: Math.round(viewer.width * 100) / 100,
                    height: Math.round(viewer.height * 100) / 100,
                },
                cameraDock,
                axesBottom: Math.round(axes.bottom * 100) / 100,
                rightBottom: Math.round(right.bottom * 100) / 100,
                tabCount: tabs.length,
                tabs,
                telemetry,
                axisCards: cards,
            };
        })()"""
    )


def assert_axis_titles_no_wrap(layout: dict, context_label: str) -> None:
    cards = layout["axisCards"]
    titles = [c["text"] for c in cards]
    assert titles == EXPECTED_AXIS_TITLES, f"[{context_label}] Axis titles mismatch: {titles}"
    for card in cards:
        assert card["lineRects"] == 1, f"[{context_label}] Card {card['index']} ({card['text']}) wrapped: {card}"
        assert card["height"] is not None and card["height"] <= 24.0, (
            f"[{context_label}] Card {card['index']} ({card['text']}) height > 24px: {card}"
        )
        assert card["scrollWidth"] <= card["clientWidth"] + 1, (
            f"[{context_label}] Card {card['index']} ({card['text']}) overflowed horizontally: {card}"
        )


def analyze_canvas_variance(png_path: Path, viewer_rect: dict) -> dict:
    with Image.open(png_path) as raw:
        img = raw.convert("RGB")
        w, h = img.size
        left = max(0, min(w - 1, int(round(viewer_rect["left"]))))
        top = max(0, min(h - 1, int(round(viewer_rect["top"]))))
        right = max(left + 1, min(w, int(round(viewer_rect["right"]))))
        bottom = max(top + 1, min(h, int(round(viewer_rect["bottom"]))))
        crop = img.crop((left, top, right, bottom))
        data = crop.tobytes()
        total = len(data) // 3
        colors = set()
        luma_sum = 0.0
        luma_sq = 0.0
        for i in range(0, len(data), 3):
            r, g, b = data[i], data[i + 1], data[i + 2]
            colors.add((r, g, b))
            y = 0.2126 * r + 0.7152 * g + 0.0722 * b
            luma_sum += y
            luma_sq += y * y
        mean = luma_sum / total if total else 0.0
        var = max(0.0, (luma_sq / total - mean * mean) if total else 0.0)
        return {
            "width": right - left,
            "height": bottom - top,
            "unique_rgb": len(colors),
            "luma_mean": round(mean, 2),
            "luma_stddev": round(math.sqrt(var), 2),
        }


def find_joint_hit_point(cdp: CDPClient, target_joint: int = 2, *, right_half_only: bool = True) -> dict | None:
    """Locate a canvas client coordinate where real Three.js raycasting hits target_joint."""
    return cdp.eval(
        f"""(() => {{
            const canvas = document.querySelector('#viewerHost canvas');
            if (!canvas || !window.SO101Viewer) return null;
            const rect = canvas.getBoundingClientRect();
            const target = {int(target_joint)};
            const rightOnly = {str(bool(right_half_only)).lower()};
            let found = null;
            // Scan a fine grid (preferring the right half where the 12V follower arm sits in side-by-side layout).
            const cols = 48;
            const rows = 36;
            const startCol = rightOnly ? Math.floor(cols * 0.45) : 2;
            for (let r = 2; r < rows - 2 && !found; r += 1) {{
                const y = rect.top + (rect.height * r) / rows;
                for (let c = startCol; c < cols - 2 && !found; c += 1) {{
                    const x = rect.left + (rect.width * c) / cols;
                    canvas.dispatchEvent(new PointerEvent('pointermove', {{
                        bubbles: true, cancelable: true, clientX: x, clientY: y, pointerId: 1, pointerType: 'mouse'
                    }}));
                    const dbg = window.SO101Viewer.getDebugState();
                    if (dbg.hoveredJoint === target) {{
                        found = {{x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10, joint: dbg.hoveredJoint}};
                    }}
                }}
            }}
            canvas.dispatchEvent(new PointerEvent('pointerleave', {{bubbles: true, pointerId: 1}}));
            return found;
        }})()"""
    )


def dispatch_cdp_mouse(cdp: CDPClient, event_type: str, x: float, y: float, *, button: str = "none", click_count: int = 0) -> None:
    params = {
        "type": event_type,
        "x": float(x),
        "y": float(y),
        "button": button,
        "clickCount": int(click_count),
    }
    if event_type in ("mousePressed", "mouseReleased"):
        params["buttons"] = 1 if event_type == "mousePressed" else 0
    cdp.send("Input.dispatchMouseEvent", params)


def is_favicon_only(entry: dict) -> bool:
    blob = json.dumps(entry, ensure_ascii=False).lower()
    return "favicon" in blob


def main() -> int:
    global HERE
    if len(sys.argv) > 1:
        if len(sys.argv) != 3 or sys.argv[1] != "--output":
            raise SystemExit("usage: capture_screenshots.py [--output DIRECTORY]")
        HERE = Path(sys.argv[2]).resolve()
    HERE.mkdir(parents=True, exist_ok=True)
    tmp_data_dir = tempfile.TemporaryDirectory(prefix="so101-workcell-data-")
    tmp_chrome_dir = tempfile.TemporaryDirectory(prefix="so101-workcell-chrome-")

    follower_holder: dict = {"transport": None, "bus": None}
    leader_holder: dict = {"transport": None, "bus": None}

    def bus_factory(cfg, port=None, read_only=False):
        if read_only:
            transport = EmulatedSerial()
            transport.port = port or "COM18"
            set_emulated_pose(transport, LEADER_INIT_RAW, update_goal=True)
            bus = STSBus(transport, expected_ids(cfg), read_only=True, timeout=0.05, port=transport.port)
            leader_holder["transport"] = transport
            leader_holder["bus"] = bus
            return bus
        transport = EmulatedSerial()
        transport.port = port or "COM17"
        set_emulated_pose(transport, FOLLOWER_POSE_SEQUENCE[0], update_goal=True)
        bus = STSBus(transport, expected_ids(cfg), read_only=False, timeout=0.05, port=transport.port)
        follower_holder["transport"] = transport
        follower_holder["bus"] = bus
        return bus

    runtime = None
    server = None
    server_thread = None
    chrome_proc = None
    cdp = None

    report: dict = {
        "ok": False,
        "environment": "Headless Chromium (SwiftShader WebGL) + in-process release_win11/app.py + EmulatedSerial COM17/COM18 + real discover_ports",
        "stages": {},
        "assertions": {},
        "screenshots": [],
        "diagnostics": {},
    }

    try:
        config = load_config(RELEASE_ROOT / "config.yaml")
        config["_root"] = str(Path(tmp_data_dir.name))
        config["calibration"]["follower_file"] = None
        config["motion"]["soft_limits"] = {name: [512, 3584] for name in JOINT_NAMES}

        with patch.object(list_ports, "comports", side_effect=make_mock_comports):
            runtime = app_module.Runtime(config=config, bus_factory=bus_factory, start_worker=True)
            server = app_module.make_server(runtime, port=0)
            server_port = server.server_address[1]
            server_thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                name="so101-workcell-qa-http",
                daemon=True,
            )
            server_thread.start()
            base_url = f"http://127.0.0.1:{server_port}/"
            report["server_url"] = base_url
            print(f"[QA] Local server started at {base_url}")

            chrome_proc, ws_url = launch_chrome(Path(tmp_chrome_dir.name))
            print(f"[QA] Headless Chromium started (pid={chrome_proc.pid})")
            cdp = CDPClient(ws_url)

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
            cdp.send(
                "Page.addScriptToEvaluateOnNewDocument",
                {
                    "source": """
                        window.__so101Errors = [];
                        window.__so101MediaCalls = [];
                        window.addEventListener('error', (event) => {
                            window.__so101Errors.push(String(event.message || event.error || 'error'));
                        });
                        window.addEventListener('unhandledrejection', (event) => {
                            window.__so101Errors.push(String(event.reason || 'unhandledrejection'));
                        });
                        try {
                            const proto = typeof MediaDevices !== 'undefined' && MediaDevices.prototype;
                            const target = proto || (navigator && navigator.mediaDevices);
                            if (target) {
                                for (const method of ['getUserMedia', 'enumerateDevices']) {
                                    const orig = target[method];
                                    if (typeof orig === 'function') {
                                        const wrapped = function(...args) {
                                            window.__so101MediaCalls.push({method, at: Date.now()});
                                            return orig.apply(this, args);
                                        };
                                        try {
                                            Object.defineProperty(target, method, {
                                                value: wrapped,
                                                configurable: true,
                                                writable: true,
                                            });
                                        } catch (_) {
                                            target[method] = wrapped;
                                        }
                                    }
                                }
                            }
                        } catch (_) {}
                    """
                },
            )

            # -------------------------------------------------------- Stage 1
            print("[QA] Stage 1: 01_workcell_iso_default.png (1440x900)...")
            cdp.send("Page.navigate", {"url": base_url})

            def _initial_ready():
                cdp.drain_events(0.04)
                dbg = cdp.eval("window.SO101Viewer ? window.SO101Viewer.getDebugState() : null")
                if not dbg:
                    return None
                if (
                    dbg.get("ready") is True
                    and dbg.get("webgl") is True
                    and int(dbg.get("meshesLoaded", 0)) >= 13
                    and int(dbg.get("framesRendered", 0)) >= 6
                ):
                    return dbg
                return None

            wait_until(_initial_ready, timeout=30.0, interval=0.1, desc="3D viewer ready + >=13 STL meshes")
            wait_until(
                lambda: cdp.eval(
                    "Array.from(document.querySelectorAll('#portSelect option')).some(o => o.value === 'COM17')"
                    " && Array.from(document.querySelectorAll('#leaderPortSelect option')).some(o => o.value === 'COM18')"
                ),
                timeout=10.0,
                interval=0.1,
                desc="COM17 & COM18 options populated",
            )
            wait_frames(cdp, 6)
            dbg1 = cdp.eval("window.SO101Viewer.getDebugState()")
            layout1 = measure_layout_and_cards(cdp)
            ports_ui = cdp.eval(
                """(() => ({
                    followerOptions: Array.from(document.querySelectorAll('#portSelect option')).map(o => ({value: o.value, text: o.textContent})),
                    leaderOptions: Array.from(document.querySelectorAll('#leaderPortSelect option')).map(o => ({value: o.value, text: o.textContent})),
                    legacyWrapHidden: document.getElementById('legacyPortsWrap').hidden,
                    portDetail: document.getElementById('portDetail').textContent,
                }))()"""
            )

            assert dbg1["meshesLoaded"] >= 13 and dbg1["meshesLoaded"] == dbg1["meshesTotal"], dbg1
            assert dbg1["meshErrors"] == [], dbg1["meshErrors"]
            assert dbg1["ready"] is True, dbg1
            assert dbg1["hasFakeObstacle"] is False, dbg1
            assert dbg1["benchMm"]["width"] == 800 and dbg1["benchMm"]["depth"] == 600, dbg1["benchMm"]
            assert len(dbg1["overheadFootprintCorners"]) == 4, dbg1["overheadFootprintCorners"]
            assert layout1["innerWidth"] == 1440 and layout1["innerHeight"] == 900, layout1
            assert layout1["docScrollHeight"] <= 900 and layout1["bodyScrollHeight"] <= 900, layout1
            assert layout1["viewerRect"]["bottom"] <= 900 and layout1["axesBottom"] <= 900 and layout1["rightBottom"] <= 900, layout1
            assert layout1["tabCount"] == 5, layout1["tabs"]
            assert_axis_titles_no_wrap(layout1, "stage1_1440x900")
            # Stage 1 polish check: #telemetryBar must not clip/truncate at 1440x900.
            tel1 = layout1["telemetry"]
            assert tel1 is not None, "Missing #telemetryBar"
            assert tel1["scrollWidth"] <= tel1["clientWidth"] + 1, f"telemetryBar horizontal overflow: {tel1}"
            assert tel1["maxItemRight"] <= tel1["rectRight"] + 1, f"telemetryBar rightmost item clipped: {tel1}"
            for item in tel1["items"]:
                assert item["scrollWidth"] <= item["clientWidth"] + 1, f"telemetryBar item truncated: {item}"
            # Verify real discover_ports + serial list denoise folded ttyS0..ttyS3
            follower_vals = [o["value"] for o in ports_ui["followerOptions"]]
            assert follower_vals == ["auto", "COM17", "COM18"], ports_ui
            assert ports_ui["legacyWrapHidden"] is False, ports_ui
            assert "4 个传统串口" in ports_ui["portDetail"], ports_ui

            # Verify #cameraDock default expanded layout on right of #viewerHost and zero startup media calls
            media_calls_stage1 = cdp.eval("window.__so101MediaCalls || []")
            assert len(media_calls_stage1) == 0, f"Stage 1 startup must not call mediaDevices: {media_calls_stage1}"
            dock1 = layout1["cameraDock"]
            assert dock1 is not None and dock1["hidden"] is False, dock1
            assert dock1["left"] >= layout1["viewerRect"]["right"] - 1.0, (dock1, layout1["viewerRect"])
            assert 250.0 <= dock1["width"] <= 270.0, f"Expected cameraDock width in 250..270px, got {dock1}"
            assert dock1["bottom"] <= 900.0, dock1
            assert dock1["cardCount"] == 2, dock1
            assert len(dock1["stages"]) == 2, dock1["stages"]
            for st in dock1["stages"]:
                assert st["width"] > 0 and st["height"] > 0 and 1.65 <= st["aspectRatio"] <= 1.90, (
                    f"Expected 16:9 stage aspect ratio in 1.65..1.90, got {st}"
                )

            shot1 = cdp.screenshot(HERE / "01_workcell_iso_default.png")
            px1 = analyze_canvas_variance(HERE / "01_workcell_iso_default.png", layout1["viewerRect"])
            assert px1["unique_rgb"] > 50 and px1["luma_stddev"] > 5.0, px1

            report["screenshots"].append(shot1)
            report["stages"]["01_workcell_iso_default"] = {
                "screenshot": shot1,
                "layout": layout1,
                "ports_ui": ports_ui,
                "media_calls_startup": media_calls_stage1,
                "debug_state": dbg1,
                "canvas_pixels": px1,
            }
            report["assertions"]["stage1_iso_default"] = {
                "passed": True,
                "meshesLoaded": dbg1["meshesLoaded"],
                "ready": dbg1["ready"],
                "hasFakeObstacle": dbg1["hasFakeObstacle"],
                "benchMm": dbg1["benchMm"],
                "overheadFootprintCornersCount": len(dbg1["overheadFootprintCorners"]),
                "docScrollHeight": layout1["docScrollHeight"],
                "bodyScrollHeight": layout1["bodyScrollHeight"],
                "tabCount": layout1["tabCount"],
                "axisTitles": [c["text"] for c in layout1["axisCards"]],
                "axisTitlesSingleLine": True,
                "telemetryNoClip": True,
                "telemetryScrollWidth": tel1["scrollWidth"],
                "telemetryClientWidth": tel1["clientWidth"],
                "telemetryMaxItemRight": tel1["maxItemRight"],
                "telemetryRectRight": tel1["rectRight"],
                "legacyPortsFolded": True,
                "startupMediaCallsCount": len(media_calls_stage1),
                "cameraDockHidden": dock1["hidden"],
                "cameraDockWidth": dock1["width"],
                "cameraDockHeight": dock1["height"],
                "cameraDockBottom": dock1["bottom"],
                "cameraDockCardCount": dock1["cardCount"],
                "cameraDockStageAspects": [s["aspectRatio"] for s in dock1["stages"]],
            }
            print(f"[QA] Captured 01_workcell_iso_default.png ({shot1['width']}x{shot1['height']}, {shot1['bytes']}B)")

            # -------------------------------------------------------- Stage 2
            print("[QA] Stage 2: 02_scene_tab_props_and_persist.png (1440x900)...")
            cdp.eval("document.getElementById('tabSceneBtn').click()")
            wait_until(
                lambda: cdp.eval("document.getElementById('panelScene').hidden === false"),
                timeout=5.0,
                desc="panelScene visible",
            )
            uvc_default_open = cdp.eval("document.getElementById('uvcDrawer').open")
            assert uvc_default_open is False, f"uvcDrawer must be collapsed by default, got {uvc_default_open}"

            cdp.eval(
                """(() => {
                    const setVal = (id, val) => {
                        const el = document.getElementById(id);
                        el.value = String(val);
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                    };
                    setVal('overheadHeightInput', 620);
                    setVal('overheadYawInput', -18);
                    setVal('matAXInput', 95);
                })()"""
            )
            wait_frames(cdp, 4)

            stored_after_edit = json.loads(cdp.eval(f"localStorage.getItem({LAYOUT_STORAGE_KEY!r})"))
            dbg2_edit = cdp.eval("window.SO101Viewer.getDebugState()")
            assert stored_after_edit["overhead"]["heightMm"] == 620, stored_after_edit
            assert stored_after_edit["overhead"]["yawDeg"] == -18, stored_after_edit
            assert stored_after_edit["matA"]["xMm"] == 95, stored_after_edit
            assert dbg2_edit["sceneLayout"]["overhead"]["heightMm"] == 620, dbg2_edit["sceneLayout"]
            assert dbg2_edit["sceneLayout"]["overhead"]["yawDeg"] == -18, dbg2_edit["sceneLayout"]
            assert dbg2_edit["sceneLayout"]["matA"]["xMm"] == 95, dbg2_edit["sceneLayout"]

            cdp.eval(
                """(() => {
                    const lock = document.getElementById('propsLockToggle');
                    lock.checked = true;
                    lock.dispatchEvent(new Event('change', {bubbles: true}));
                })()"""
            )
            wait_frames(cdp, 6)

            dbg2_locked = cdp.eval("window.SO101Viewer.getDebugState()")
            stored_after_lock = json.loads(cdp.eval(f"localStorage.getItem({LAYOUT_STORAGE_KEY!r})"))
            assert dbg2_locked["sceneLayout"]["locked"] is True, dbg2_locked["sceneLayout"]
            assert stored_after_lock["locked"] is True, stored_after_lock

            layout2 = measure_layout_and_cards(cdp)
            assert layout2["docScrollHeight"] <= 900 and layout2["bodyScrollHeight"] <= 900, layout2
            shot2 = cdp.screenshot(HERE / "02_scene_tab_props_and_persist.png")
            report["screenshots"].append(shot2)
            print(f"[QA] Captured 02_scene_tab_props_and_persist.png ({shot2['width']}x{shot2['height']}, {shot2['bytes']}B)")

            # Select overhead prop pill first, then click resetLayoutBtn and verify both layout defaults AND prop pill clear.
            cdp.eval("document.getElementById('selectPropOverheadBtn').click()")
            wait_frames(cdp, 2)
            overhead_pill_active_before = cdp.eval(
                "document.getElementById('selectPropOverheadBtn').classList.contains('active-view')"
            )
            selected_prop_before = cdp.eval("window.SO101Viewer.getDebugState().selectedProp")
            assert overhead_pill_active_before is True, "Expected selectPropOverheadBtn active-view before reset"
            assert selected_prop_before == "overhead", f"Expected selectedProp='overhead' before reset, got {selected_prop_before}"

            cdp.eval("document.getElementById('resetLayoutBtn').click()")
            wait_frames(cdp, 4)
            dbg2_reset = cdp.eval("window.SO101Viewer.getDebugState()")
            stored_after_reset = json.loads(cdp.eval(f"localStorage.getItem({LAYOUT_STORAGE_KEY!r})"))
            overhead_pill_active_after = cdp.eval(
                "document.getElementById('selectPropOverheadBtn').classList.contains('active-view')"
            )
            assert overhead_pill_active_after is False, "resetLayoutBtn must clear active-view on selectPropOverheadBtn"
            assert dbg2_reset["selectedProp"] is None, f"resetLayoutBtn must clear selectedProp, got {dbg2_reset['selectedProp']}"
            assert dbg2_reset["sceneLayout"]["overhead"]["heightMm"] == 550, dbg2_reset["sceneLayout"]
            assert dbg2_reset["sceneLayout"]["overhead"]["yawDeg"] == -24, dbg2_reset["sceneLayout"]
            assert dbg2_reset["sceneLayout"]["matA"]["xMm"] == 105, dbg2_reset["sceneLayout"]
            assert dbg2_reset["sceneLayout"]["locked"] is False, dbg2_reset["sceneLayout"]
            assert stored_after_reset["overhead"]["heightMm"] == 550, stored_after_reset
            assert stored_after_reset["locked"] is False, stored_after_reset

            report["stages"]["02_scene_tab_props_and_persist"] = {
                "screenshot": shot2,
                "uvc_default_open": uvc_default_open,
                "stored_after_lock": stored_after_lock,
                "sceneLayout_locked": dbg2_locked["sceneLayout"],
                "sceneLayout_after_reset": dbg2_reset["sceneLayout"],
                "overheadPillActiveBeforeReset": overhead_pill_active_before,
                "overheadPillActiveAfterReset": overhead_pill_active_after,
            }
            report["assertions"]["stage2_scene_props_persist_reset"] = {
                "passed": True,
                "uvcDrawerDefaultOpen": uvc_default_open,
                "persistedHeightMm": stored_after_edit["overhead"]["heightMm"],
                "persistedYawDeg": stored_after_edit["overhead"]["yawDeg"],
                "persistedMatAXMm": stored_after_edit["matA"]["xMm"],
                "viewerHeightMm": dbg2_edit["sceneLayout"]["overhead"]["heightMm"],
                "lockedAfterToggle": dbg2_locked["sceneLayout"]["locked"],
                "overheadPillActiveBeforeReset": overhead_pill_active_before,
                "overheadPillActiveAfterReset": overhead_pill_active_after,
                "selectedPropAfterReset": dbg2_reset["selectedProp"],
                "resetHeightMm": dbg2_reset["sceneLayout"]["overhead"]["heightMm"],
                "resetLocked": dbg2_reset["sceneLayout"]["locked"],
            }

            # -------------------------------------------------------- Stage 3
            print("[QA] Stage 3: 03_overhead_pov.png (1440x900)...")
            cdp.eval("document.getElementById('viewOverheadPovBtn').click()")
            time.sleep(0.45)
            wait_frames(cdp, 6)
            dbg3 = cdp.eval("window.SO101Viewer.getDebugState()")
            cam_label3 = cdp.eval("document.getElementById('cameraModeLabel').textContent")
            assert dbg3["activeCameraMode"] == "overhead_pov", dbg3
            assert "顶视" in cam_label3, cam_label3

            layout3 = measure_layout_and_cards(cdp)
            shot3 = cdp.screenshot(HERE / "03_overhead_pov.png")
            px3 = analyze_canvas_variance(HERE / "03_overhead_pov.png", layout3["viewerRect"])
            assert px3["unique_rgb"] > 30 and px3["luma_stddev"] > 3.0, px3
            report["screenshots"].append(shot3)
            report["stages"]["03_overhead_pov"] = {
                "screenshot": shot3,
                "cameraModeLabel": cam_label3,
                "activeCameraMode": dbg3["activeCameraMode"],
                "cameraPose": dbg3["cameraPose"],
                "canvas_pixels": px3,
            }
            report["assertions"]["stage3_overhead_pov"] = {
                "passed": True,
                "activeCameraMode": dbg3["activeCameraMode"],
                "cameraModeLabel": cam_label3,
                "canvasUniqueRgb": px3["unique_rgb"],
            }
            print(f"[QA] Captured 03_overhead_pov.png ({shot3['width']}x{shot3['height']}, {shot3['bytes']}B)")

            # -------------------------------------------------------- Stage 4
            print("[QA] Stage 4: 04_wrist_pov.png (1440x900)...")
            # Connect follower COM17 in a downward-inspecting pose above mats A/B and tilt wristPitchInput=-25
            # so the 100W wrist POV clearly frames BOTH gripper jaws AND the 800x600 bench / calibration mats.
            cdp.eval("document.getElementById('tabSerialBtn').click()")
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
                desc="follower COM17 connected for wrist POV inspect pose",
            )
            wrist_inspect_pose = [2048, 1780, 2460, 2560, 2048, 1840]
            assert follower_holder["transport"] is not None
            set_emulated_pose(follower_holder["transport"], wrist_inspect_pose, update_goal=True)
            wait_until(
                lambda: cdp.eval("window.SO101Viewer.getDebugState().liveRaw") == wrist_inspect_pose,
                timeout=6.0,
                interval=0.1,
                desc="wrist inspect pose polled into viewer",
            )
            cdp.eval(
                """(() => {
                    document.getElementById('tabSceneBtn').click();
                    const el = document.getElementById('wristPitchInput');
                    el.value = '-6';
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                })()"""
            )
            cdp.eval("document.getElementById('viewWristPovBtn').click()")
            time.sleep(0.45)
            wait_frames(cdp, 6)
            dbg4 = cdp.eval("window.SO101Viewer.getDebugState()")
            cam_label4 = cdp.eval("document.getElementById('cameraModeLabel').textContent")
            assert dbg4["activeCameraMode"] == "wrist_pov", dbg4
            assert dbg4["sceneLayout"]["wrist"]["pitchDeg"] == -6, dbg4["sceneLayout"]["wrist"]
            assert "腕部" in cam_label4, cam_label4

            layout4 = measure_layout_and_cards(cdp)
            shot4 = cdp.screenshot(HERE / "04_wrist_pov.png")
            px4 = analyze_canvas_variance(HERE / "04_wrist_pov.png", layout4["viewerRect"])
            assert px4["unique_rgb"] > 200 and px4["luma_stddev"] > 10.0, px4

            # Restore wristPitchInput back to 0, clear temporary trail, and disconnect COM17 before Stage 5.
            cdp.eval(
                """(() => {
                    const el = document.getElementById('wristPitchInput');
                    el.value = '0';
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    document.getElementById('clearTrailBtn').click();
                    document.getElementById('tabSerialBtn').click();
                    document.getElementById('disconnectBtn').click();
                })()"""
            )
            wait_until(
                lambda: runtime.status()["connected"] is False,
                timeout=8.0,
                interval=0.1,
                desc="follower COM17 disconnected after Stage 4",
            )
            wait_frames(cdp, 3)
            wrist_pitch_restored = cdp.eval("window.SO101Viewer.getDebugState().sceneLayout.wrist.pitchDeg")
            assert wrist_pitch_restored == 0, f"Expected wrist pitch restored to 0, got {wrist_pitch_restored}"

            report["screenshots"].append(shot4)
            report["stages"]["04_wrist_pov"] = {
                "screenshot": shot4,
                "cameraModeLabel": cam_label4,
                "activeCameraMode": dbg4["activeCameraMode"],
                "wristInspectPose": wrist_inspect_pose,
                "wristPitchDuringCapture": dbg4["sceneLayout"]["wrist"]["pitchDeg"],
                "wristPitchRestored": wrist_pitch_restored,
                "cameraPose": dbg4["cameraPose"],
                "canvas_pixels": px4,
            }
            report["assertions"]["stage4_wrist_pov"] = {
                "passed": True,
                "activeCameraMode": dbg4["activeCameraMode"],
                "cameraModeLabel": cam_label4,
                "wristInspectPose": wrist_inspect_pose,
                "wristPitchDuringCapture": dbg4["sceneLayout"]["wrist"]["pitchDeg"],
                "wristPitchRestored": wrist_pitch_restored,
                "canvasUniqueRgb": px4["unique_rgb"],
                "canvasLumaStddev": px4["luma_stddev"],
            }
            print(f"[QA] Captured 04_wrist_pov.png ({shot4['width']}x{shot4['height']}, {shot4['bytes']}B)")

            # -------------------------------------------------------- Stage 5
            print("[QA] Stage 5: 05_trail_raycast_connected.png (1440x900)...")
            cdp.eval("document.getElementById('viewIsoBtn').click()")
            cdp.eval("document.getElementById('tabSerialBtn').click()")
            wait_frames(cdp, 6)
            assert cdp.eval("window.SO101Viewer.getDebugState().activeCameraMode") == "orbit"

            # Connect 12V follower COM17 and mount 7.4V leader COM18.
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
                desc="leader COM18 mounted",
            )

            follower_transport = follower_holder["transport"]
            assert follower_transport is not None
            # Advance emulated follower across distinct poses so live polls build a real 3D TCP trail.
            for idx, pose in enumerate(FOLLOWER_POSE_SEQUENCE[1:], start=1):
                set_emulated_pose(follower_transport, pose, update_goal=True)
                wait_until(
                    lambda expected=pose: cdp.eval("window.SO101Viewer.getDebugState().liveRaw") == expected,
                    timeout=6.0,
                    interval=0.1,
                    desc=f"live pose step {idx} polled into viewer",
                )
                wait_frames(cdp, 2)

            dbg5_trail = cdp.eval("window.SO101Viewer.getDebugState()")
            assert dbg5_trail["trailPointsCount"] >= 3, f"Expected trailPointsCount >= 3, got {dbg5_trail}"
            assert dbg5_trail["trailVisible"] is True, dbg5_trail

            # Real WebGL raycasting test on joint index 2 (肘部 / lower_arm).
            hit_pt = find_joint_hit_point(cdp, target_joint=2)
            assert hit_pt is not None, "Could not locate projected lower_arm (jointIndex=2) on 3D canvas"

            # Move mouse to empty corner first, verify clean state, then real CDP hover & click on lower_arm.
            dispatch_cdp_mouse(cdp, "mouseMoved", 4, 4)
            time.sleep(0.08)
            dispatch_cdp_mouse(cdp, "mouseMoved", hit_pt["x"], hit_pt["y"])
            wait_until(
                lambda: cdp.eval("window.SO101Viewer.getDebugState().hoveredJoint === 2"),
                timeout=5.0,
                interval=0.05,
                desc="real CDP raycast hover on joint 2",
            )
            card2_hovered = cdp.eval("document.getElementById('joint-card-2').classList.contains('is-hovered')")
            assert card2_hovered is True, "Expected #joint-card-2 to gain is-hovered on real 3D hover"

            dispatch_cdp_mouse(cdp, "mousePressed", hit_pt["x"], hit_pt["y"], button="left", click_count=1)
            dispatch_cdp_mouse(cdp, "mouseReleased", hit_pt["x"], hit_pt["y"], button="left", click_count=1)
            wait_until(
                lambda: cdp.eval("window.SO101Viewer.getDebugState().selectedJoint === 2"),
                timeout=5.0,
                interval=0.05,
                desc="real CDP raycast click select on joint 2",
            )
            card2_selected = cdp.eval("document.getElementById('joint-card-2').classList.contains('is-selected')")
            assert card2_selected is True, "Expected #joint-card-2 to gain is-selected on real 3D click"

            # Also verify card -> 3D reverse hover on #joint-card-2 without error.
            cdp.eval(
                """(() => {
                    const card = document.getElementById('joint-card-2');
                    card.dispatchEvent(new MouseEvent('mouseenter', {bubbles: false}));
                })()"""
            )
            wait_frames(cdp, 2)

            # Directly click uvcTopStartBtn inside visible #cameraDock to verify graceful headless degradation;
            # keep uvcDrawer collapsed by default (no need to force it open).
            cdp.eval("document.getElementById('uvcTopStartBtn').click()")
            time.sleep(0.55)
            cdp.drain_events(0.15)
            uvc_after = cdp.eval(
                """(() => ({
                    drawerOpen: document.getElementById('uvcDrawer').open,
                    dockHidden: document.getElementById('cameraDock').hidden,
                    topPlaceholderHidden: document.getElementById('uvcTopPlaceholder').hidden,
                    topPlaceholderText: document.getElementById('uvcTopPlaceholder').textContent,
                    uvcStatus: document.getElementById('uvcStatus').textContent,
                    mediaCalls: (window.__so101MediaCalls || []).map(c => c.method),
                }))()"""
            )
            assert uvc_after["dockHidden"] is False, uvc_after
            assert uvc_after["drawerOpen"] is False, f"uvcDrawer should stay collapsed by default: {uvc_after}"
            assert uvc_after["topPlaceholderHidden"] is False, uvc_after
            assert (
                "无法打开" in uvc_after["topPlaceholderText"]
                or "设备" in uvc_after["topPlaceholderText"]
                or "摄像头" in uvc_after["topPlaceholderText"]
            ), uvc_after
            assert "getUserMedia" in uvc_after["mediaCalls"], uvc_after

            # Re-hover hit_pt so both is-hovered & is-selected and 3D highlight show in screenshot 5.
            dispatch_cdp_mouse(cdp, "mouseMoved", hit_pt["x"], hit_pt["y"])
            wait_frames(cdp, 6)

            dbg5 = cdp.eval("window.SO101Viewer.getDebugState()")
            layout5 = measure_layout_and_cards(cdp)
            assert all(c["rawText"] != "raw —" for c in layout5["axisCards"]), layout5["axisCards"]
            assert all((not c["leaderHidden"]) and ("主臂只读 raw" in c["leaderText"]) for c in layout5["axisCards"]), layout5["axisCards"]
            assert layout5["axisCards"][2]["selected"] is True, layout5["axisCards"][2]
            assert layout5["axisCards"][2]["hovered"] is True, layout5["axisCards"][2]

            shot5 = cdp.screenshot(HERE / "05_trail_raycast_connected.png")
            report["screenshots"].append(shot5)
            report["stages"]["05_trail_raycast_connected"] = {
                "screenshot": shot5,
                "hit_point": hit_pt,
                "uvc_after_click": uvc_after,
                "debug_state": dbg5,
                "axis_cards": layout5["axisCards"],
            }
            report["assertions"]["stage5_trail_raycast_connected_uvc"] = {
                "passed": True,
                "followerConnected": True,
                "leaderConnected": True,
                "trailPointsCount": dbg5["trailPointsCount"],
                "raycastHitPoint": hit_pt,
                "raycastHoveredJoint": dbg5["hoveredJoint"],
                "raycastSelectedJoint": dbg5["selectedJoint"],
                "card2IsHovered": layout5["axisCards"][2]["hovered"],
                "card2IsSelected": layout5["axisCards"][2]["selected"],
                "liveReadbacksPopulated": True,
                "leaderReadbacksPopulated": True,
                "uvcHeadlessFallbackClean": True,
                "uvcStatus": uvc_after["uvcStatus"],
            }
            print(
                f"[QA] Captured 05_trail_raycast_connected.png ({shot5['width']}x{shot5['height']}, "
                f"trail={dbg5['trailPointsCount']}, hit={hit_pt})"
            )

            # -------------------------------------------------------- Stage 6
            print("[QA] Stage 6: 06_compact_1024x768.png (1024x768)...")
            cdp.eval("document.getElementById('tabSerialBtn').click()")
            cdp.send(
                "Emulation.setDeviceMetricsOverride",
                {"width": 1024, "height": 768, "deviceScaleFactor": 1, "mobile": False},
            )
            time.sleep(0.45)
            wait_frames(cdp, 6)

            layout6 = measure_layout_and_cards(cdp)
            dock6 = layout6["cameraDock"]
            assert layout6["innerWidth"] == 1024 and layout6["innerHeight"] == 768, layout6
            assert layout6["docScrollHeight"] <= 768, f"1024x768 docScrollHeight overflow: {layout6}"
            assert layout6["bodyScrollHeight"] <= 768, f"1024x768 bodyScrollHeight overflow: {layout6}"
            assert layout6["viewerRect"]["height"] >= 200, (
                f"1024x768 viewerHeight must be >= 200px, got {layout6['viewerRect']}"
            )
            assert layout6["viewerRect"]["bottom"] <= 768 and layout6["axesBottom"] <= 768 and layout6["rightBottom"] <= 768, layout6
            assert dock6 is not None and dock6["hidden"] is False, dock6
            assert 250.0 <= dock6["width"] <= 270.0, f"1024x768 cameraDock width must be in 250..270px, got {dock6}"
            assert dock6["bottom"] <= 768.0, f"1024x768 cameraDock bottom overflow: {dock6}"
            assert dock6["left"] >= layout6["viewerRect"]["right"] - 1.0, (dock6, layout6["viewerRect"])
            assert layout6["tabCount"] == 5, layout6["tabs"]
            for tab in layout6["tabs"]:
                assert tab["height"] <= 34.0, f"1024x768 tab wrapped (height > 34px): {tab}"
                assert tab["lineRects"] == 1, f"1024x768 tab wrapped onto multiple lines: {tab}"
            assert_axis_titles_no_wrap(layout6, "stage6_1024x768")

            shot6 = cdp.screenshot(HERE / "06_compact_1024x768.png")
            report["screenshots"].append(shot6)
            report["stages"]["06_compact_1024x768"] = {
                "screenshot": shot6,
                "layout": layout6,
            }
            report["assertions"]["stage6_compact_1024x768"] = {
                "passed": True,
                "innerWidth": layout6["innerWidth"],
                "innerHeight": layout6["innerHeight"],
                "docScrollHeight": layout6["docScrollHeight"],
                "bodyScrollHeight": layout6["bodyScrollHeight"],
                "viewerWidth": layout6["viewerRect"]["width"],
                "viewerHeight": layout6["viewerRect"]["height"],
                "viewerBottom": layout6["viewerRect"]["bottom"],
                "cameraDockWidth": dock6["width"],
                "cameraDockHeight": dock6["height"],
                "cameraDockBottom": dock6["bottom"],
                "axesBottom": layout6["axesBottom"],
                "rightBottom": layout6["rightBottom"],
                "tabHeights": [t["height"] for t in layout6["tabs"]],
                "allTabsSingleLine": True,
                "axisTitles": [c["text"] for c in layout6["axisCards"]],
                "axisTitlesSingleLine": True,
            }
            print(f"[QA] Captured 06_compact_1024x768.png ({shot6['width']}x{shot6['height']}, {shot6['bytes']}B)")

            # -------------------------------------------------------- Stage 7
            print("[QA] Stage 7: 07_camera_dock_free_add.png (1440x900)...")
            cdp.send(
                "Emulation.setDeviceMetricsOverride",
                {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            )
            cdp.eval("document.getElementById('tabSerialBtn').click()")
            time.sleep(0.3)
            wait_frames(cdp, 6)

            cdp.eval(
                """(() => {
                    const addCam = (name) => {
                        const input = document.getElementById('cameraNameInput');
                        input.value = name;
                        document.getElementById('cameraAddBtn').click();
                    };
                    addCam('侧视工位');
                    addCam('物料检测');
                    document.getElementById('camera-mirror-cam_3').click();
                    const list = document.getElementById('cameraCardList');
                    const cam3 = document.getElementById('camera-card-cam_3');
                    if (list && cam3) {
                        const padTop = parseFloat(getComputedStyle(list).paddingTop) || 0;
                        const delta = cam3.getBoundingClientRect().top - list.getBoundingClientRect().top;
                        list.scrollTop = Math.max(0, Math.round(list.scrollTop + delta - padTop));
                    }
                })()"""
            )
            time.sleep(0.15)
            wait_frames(cdp, 6)

            layout7 = measure_layout_and_cards(cdp)
            dock7 = layout7["cameraDock"]
            cam3_mirror_state = cdp.eval(
                """(() => ({
                    videoMirrored: document.getElementById('camera-video-cam_3').classList.contains('mirrored'),
                    btnActive: document.getElementById('camera-mirror-cam_3').classList.contains('active-view'),
                    globalMirrorChecked: document.getElementById('uvcMirrorToggle').checked,
                }))()"""
            )
            stored_cameras_7 = json.loads(cdp.eval(f"localStorage.getItem({CAMERA_STORAGE_KEY!r})"))
            assert layout7["innerWidth"] == 1440 and layout7["innerHeight"] == 900, layout7
            assert dock7["hidden"] is False and dock7["cardCount"] == 4, dock7
            assert dock7["countBadgeText"] == "4 路", dock7
            assert layout7["docScrollHeight"] <= 900 and layout7["bodyScrollHeight"] <= 900, layout7
            assert dock7["bottom"] <= 900.0, dock7
            assert dock7["listScrollHeight"] > dock7["listClientHeight"], (
                f"Expected #cameraCardList local overflow scrolling with 4 cards, got {dock7}"
            )
            assert dock7["listScrollTop"] > 0, f"Expected #cameraCardList scrolled to cam_3 (listScrollTop > 0), got {dock7}"
            assert cam3_mirror_state["videoMirrored"] is False and cam3_mirror_state["btnActive"] is False, cam3_mirror_state
            assert cam3_mirror_state["globalMirrorChecked"] is False, cam3_mirror_state
            assert len(stored_cameras_7["cameras"]) == 4, stored_cameras_7
            assert [c["name"] for c in stored_cameras_7["cameras"]] == ["200W 顶视", "100W 腕部", "侧视工位", "物料检测"], stored_cameras_7
            assert stored_cameras_7["cameras"][2]["mirror"] is False, stored_cameras_7

            shot7 = cdp.screenshot(HERE / "07_camera_dock_free_add.png")
            report["screenshots"].append(shot7)
            report["stages"]["07_camera_dock_free_add"] = {
                "screenshot": shot7,
                "layout": layout7,
                "cam3_mirror_state": cam3_mirror_state,
                "stored_cameras": stored_cameras_7,
            }
            report["assertions"]["stage7_camera_dock_free_add"] = {
                "passed": True,
                "cardCount": dock7["cardCount"],
                "countBadgeText": dock7["countBadgeText"],
                "docScrollHeight": layout7["docScrollHeight"],
                "bodyScrollHeight": layout7["bodyScrollHeight"],
                "listScrollHeight": dock7["listScrollHeight"],
                "listClientHeight": dock7["listClientHeight"],
                "listScrollTop": dock7["listScrollTop"],
                "persistedCameraNames": [c["name"] for c in stored_cameras_7["cameras"]],
                "cam3Mirrored": cam3_mirror_state["videoMirrored"],
            }
            print(
                f"[QA] Captured 07_camera_dock_free_add.png ({shot7['width']}x{shot7['height']}, "
                f"cards={dock7['cardCount']}, scroll={dock7['listScrollHeight']}/{dock7['listClientHeight']})"
            )

            # -------------------------------------------------------- Stage 8
            print("[QA] Stage 8: 08_camera_dock_collapsed.png (delete 4th, collapse dock, re-expand & reset, 1440x900)...")
            viewer_width_before_collapse = layout7["viewerRect"]["width"]
            cdp.eval("document.getElementById('camera-del-cam_4').click()")
            wait_frames(cdp, 2)
            layout8_after_del = measure_layout_and_cards(cdp)
            cam4_removed = cdp.eval("document.getElementById('camera-card-cam_4') === null")
            stored_cameras_after_del = json.loads(cdp.eval(f"localStorage.getItem({CAMERA_STORAGE_KEY!r})"))
            assert cam4_removed is True, "Deleted 4th camera DOM node must be removed"
            assert layout8_after_del["cameraDock"]["cardCount"] == 3, layout8_after_del["cameraDock"]
            assert len(stored_cameras_after_del["cameras"]) == 3, stored_cameras_after_del
            assert [c["name"] for c in stored_cameras_after_del["cameras"]] == ["200W 顶视", "100W 腕部", "侧视工位"], stored_cameras_after_del

            # Collapse camera dock and verify viewer widens by >= 200px
            cdp.eval("document.getElementById('cameraDockToggleBtn').click()")
            time.sleep(0.25)
            wait_frames(cdp, 6)
            layout8_collapsed = measure_layout_and_cards(cdp)
            stored_cameras_collapsed = json.loads(cdp.eval(f"localStorage.getItem({CAMERA_STORAGE_KEY!r})"))
            viewer_width_gain = round(layout8_collapsed["viewerRect"]["width"] - viewer_width_before_collapse, 2)
            assert layout8_collapsed["cameraDock"]["hidden"] is True, layout8_collapsed["cameraDock"]
            assert layout8_collapsed["cameraDock"]["toggleBtnText"] == "展开相机 (3)", layout8_collapsed["cameraDock"]
            assert viewer_width_gain >= 200.0, (
                f"Expected viewer width to grow by >= 200px after collapse, got +{viewer_width_gain}px "
                f"({viewer_width_before_collapse} -> {layout8_collapsed['viewerRect']['width']})"
            )
            assert layout8_collapsed["docScrollHeight"] <= 900 and layout8_collapsed["bodyScrollHeight"] <= 900, layout8_collapsed
            assert stored_cameras_collapsed["dockOpen"] is False, stored_cameras_collapsed

            shot8 = cdp.screenshot(HERE / "08_camera_dock_collapsed.png")
            px8 = analyze_canvas_variance(HERE / "08_camera_dock_collapsed.png", layout8_collapsed["viewerRect"])
            assert px8["unique_rgb"] > 50 and px8["luma_stddev"] > 5.0, px8
            report["screenshots"].append(shot8)

            # Re-expand dock and reset to default 2 cameras
            cdp.eval("document.getElementById('cameraDockToggleBtn').click()")
            time.sleep(0.2)
            wait_frames(cdp, 4)
            dock_reexpanded_hidden = cdp.eval("document.getElementById('cameraDock').hidden")
            assert dock_reexpanded_hidden is False, "cameraDock must expand when toggle clicked again"

            cdp.eval("document.getElementById('cameraResetBtn').click()")
            wait_frames(cdp, 4)
            layout8_restored = measure_layout_and_cards(cdp)
            stored_cameras_restored = json.loads(cdp.eval(f"localStorage.getItem({CAMERA_STORAGE_KEY!r})"))
            assert layout8_restored["cameraDock"]["hidden"] is False, layout8_restored["cameraDock"]
            assert layout8_restored["cameraDock"]["cardCount"] == 2, layout8_restored["cameraDock"]
            assert layout8_restored["cameraDock"]["countBadgeText"] == "2 路", layout8_restored["cameraDock"]
            assert [c["id"] for c in stored_cameras_restored["cameras"]] == ["top", "wrist"], stored_cameras_restored
            assert stored_cameras_restored["dockOpen"] is True, stored_cameras_restored
            assert layout8_restored["docScrollHeight"] <= 900 and layout8_restored["bodyScrollHeight"] <= 900, layout8_restored

            report["stages"]["08_camera_dock_collapsed"] = {
                "screenshot": shot8,
                "layout_after_delete": layout8_after_del,
                "layout_collapsed": layout8_collapsed,
                "layout_restored": layout8_restored,
                "viewer_width_before_collapse": viewer_width_before_collapse,
                "viewer_width_after_collapse": layout8_collapsed["viewerRect"]["width"],
                "viewer_width_gain": viewer_width_gain,
                "stored_after_delete": stored_cameras_after_del,
                "stored_collapsed": stored_cameras_collapsed,
                "stored_restored": stored_cameras_restored,
                "canvas_pixels": px8,
            }
            report["assertions"]["stage8_camera_dock_delete_toggle_reset"] = {
                "passed": True,
                "cardCountAfterDelete": layout8_after_del["cameraDock"]["cardCount"],
                "cam4Removed": cam4_removed,
                "dockHiddenWhenCollapsed": layout8_collapsed["cameraDock"]["hidden"],
                "viewerWidthBeforeCollapse": viewer_width_before_collapse,
                "viewerWidthAfterCollapse": layout8_collapsed["viewerRect"]["width"],
                "viewerWidthGainPx": viewer_width_gain,
                "reexpandedHidden": dock_reexpanded_hidden,
                "cardCountAfterReset": layout8_restored["cameraDock"]["cardCount"],
                "restoredIds": [c["id"] for c in stored_cameras_restored["cameras"]],
            }
            print(
                f"[QA] Captured 08_camera_dock_collapsed.png ({shot8['width']}x{shot8['height']}, "
                f"viewerWidth {viewer_width_before_collapse} -> {layout8_collapsed['viewerRect']['width']}, +{viewer_width_gain}px)"
            )

            # Real controls, isolated headless browser: smallest supported desktop.
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": 1280, "height": 720, "deviceScaleFactor": 1.5, "mobile": False,
            })
            control_layout = cdp.eval("""(() => {
                document.getElementById('tabControlBtn').click();
                const panel = document.getElementById('panelControl');
                panel.scrollTop = 0;
                const box = panel.getBoundingClientRect();
                const ids = ['controlGuide','slider-0','slider-1','slider-2','slider-3','slider-4','slider-5',
                    'targetBtn','presetButtons','presetMoveBtn'];
                return { dpi: devicePixelRatio, width: innerWidth, height: innerHeight,
                    visibleWithoutScroll: Object.fromEntries(ids.map(id => {
                        const r = document.getElementById(id).getBoundingClientRect();
                        return [id, r.height > 0 && r.top >= box.top && r.bottom <= box.bottom];
                    })), canScroll: panel.scrollHeight > panel.clientHeight,
                    advancedClosed: !panel.querySelector('.target-details').open };
            })()""")
            assert (control_layout["width"], control_layout["height"], control_layout["dpi"]) == (1280, 720, 1.5), control_layout
            assert control_layout["advancedClosed"] and control_layout["canScroll"], control_layout
            control_layout["screenshot"] = cdp.screenshot(HERE / "10_controls_1280x720_150dpi.png")
            assert all(control_layout["visibleWithoutScroll"].values()), control_layout
            report["assertions"]["first_screen_controls_150dpi"] = control_layout

            # Stress simultaneous alerts in the same isolated fake-hardware browser.
            # Freeze API polling after the eight interactive cases so it cannot change
            # this deliberately simultaneous synthetic UI state while we capture it.
            cdp.eval("""(() => {
              const fetchOriginal = window.fetch;
              window.fetch = (url, ...args) => String(url).endsWith('/api/status')
                ? new Promise(() => {}) : fetchOriginal(url, ...args);
              document.getElementById('tabSerialBtn').click();
            })()""")
            time.sleep(0.6)
            notice_results = []
            for width, height in ((1280, 720), (1280, 800), (1440, 900)):
                cdp.send("Emulation.setDeviceMetricsOverride", {
                    "width": width, "height": height, "deviceScaleFactor": 1.5, "mobile": False,
                })
                geometry = cdp.eval("""(() => {
                    const ids = ['connectionError','estopNotice','unloadFeedback','focusNotice'];
                    for (const id of ids) document.getElementById(id).hidden = false;
                    document.getElementById('connectionError').textContent =
                      '串口连接已失效。请检查 USB 线、扩展坞和供电，重插后刷新串口并重新连接。';
                    document.getElementById('unloadFeedback').textContent =
                      '尚未确认六轴全部卸力；请在现场核对状态，必要时直接断电。';
                    const stack = document.querySelector('.notice-stack').getBoundingClientRect();
                    const controls = ['estopBtn','tabSerialBtn','tabControlBtn','tabRecordBtn',
                      'portsBtn','connectBtn','disconnectBtn','resetEstopBtn'];
                    return { width: innerWidth, height: innerHeight, dpi: devicePixelRatio,
                      alerts: ids.map(id => {
                        const r = document.getElementById(id).getBoundingClientRect();
                        return r.height > 0 && r.bottom <= stack.bottom + 1;
                      }),
                      clicks: controls.map(id => {
                        const el = document.getElementById(id), r = el.getBoundingClientRect();
                        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                        return { id, hit: !!hit && el.contains(hit),
                          overlaps: id !== 'resetEstopBtn' &&
                            (Math.min(r.right, stack.right) > Math.max(r.left, stack.left)) &&
                            (Math.min(r.bottom, stack.bottom) > Math.max(r.top, stack.top)) };
                      })
                    };
                })()""")
                assert geometry["width"] == width and geometry["height"] == height and geometry["dpi"] == 1.5, geometry
                assert all(geometry["alerts"]), geometry
                assert all(row["hit"] and not row["overlaps"] for row in geometry["clicks"]), geometry
                geometry["screenshot"] = cdp.screenshot(HERE / f"09_notifications_{width}x{height}_150dpi.png")
                notice_results.append(geometry)
            report["assertions"]["alerts_do_not_cover_controls_at_150dpi"] = notice_results

            # -------------------------------------------------------- Final Error Audit
            cdp.drain_events(0.25)
            page_errors = cdp.eval("window.__so101Errors || []")
            non_favicon_console_errors = [e for e in cdp.console_errors if not is_favicon_only(e)]
            non_favicon_http_errors = [e for e in cdp.http_errors if not is_favicon_only(e)]
            non_favicon_log_errors = [e for e in cdp.log_errors if not is_favicon_only(e)]

            report["diagnostics"] = {
                "page_errors": page_errors,
                "page_exceptions": cdp.page_exceptions,
                "console_errors": cdp.console_errors,
                "non_favicon_console_errors": non_favicon_console_errors,
                "http_errors": cdp.http_errors,
                "non_favicon_http_errors": non_favicon_http_errors,
                "log_errors": cdp.log_errors,
                "non_favicon_log_errors": non_favicon_log_errors,
                "external_requests": cdp.external_requests,
                "total_requests": len(cdp.all_requests),
                "network_failed": cdp.network_failed,
            }

            camera_api_requests = [r for r in cdp.all_requests if "/api/cameras" in str(r)]
            assert not page_errors, f"Uncaught page_errors: {page_errors}"
            assert not cdp.page_exceptions, f"CDP page_exceptions: {cdp.page_exceptions}"
            assert not cdp.external_requests, f"External requests detected: {cdp.external_requests}"
            assert not camera_api_requests, f"Forbidden /api/cameras requests detected: {camera_api_requests}"
            assert not non_favicon_console_errors, f"Non-favicon console_errors: {non_favicon_console_errors}"
            assert not non_favicon_http_errors, f"Non-favicon http_errors: {non_favicon_http_errors}"

            report["assertions"]["zero_errors_and_zero_external_requests"] = {
                "passed": True,
                "page_errors": 0,
                "page_exceptions": 0,
                "external_requests": 0,
                "non_favicon_console_errors": 0,
                "non_favicon_http_errors": 0,
                "total_local_requests": len(cdp.all_requests),
            }
            report["ok"] = True
            return 0
    finally:
        (HERE / "acceptance_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if cdp is not None:
            cdp.close()
        if chrome_proc is not None and chrome_proc.poll() is None:
            chrome_proc.terminate()
            try:
                chrome_proc.wait(timeout=5)
            except Exception:
                chrome_proc.kill()
        if server is not None:
            server.shutdown()
            server.server_close()
        if server_thread is not None:
            server_thread.join(timeout=2)
        if runtime is not None:
            runtime.close()
        tmp_data_dir.cleanup()
        tmp_chrome_dir.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
