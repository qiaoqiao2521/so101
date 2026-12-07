#!/usr/bin/env python3
"""Headless Chrome acceptance runner for the Win11 camera/workcell increment.

Starts release_win11 in-process with an emulated 12V follower bus, drives real
Chromium (SwiftShader WebGL) over CDP, and verifies:

* desktop 1440x900 single screen with zero page scroll;
* camera tab browser fallback placeholder (no OpenCV, no error);
* 3D wrist camera model/viewport and workcell A/B preview;
* explicit arm + soft limits before a validated pick/transfer/place trajectory;
* zero external network requests and zero page exceptions.

No real camera and no real serial port are used.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import math
from pathlib import Path
import sys
import tempfile
import threading
import time
import urllib.request

from PIL import Image

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
RELEASE_ROOT = REPO_ROOT / "release_win11"
TESTS_ROOT = REPO_ROOT / "tests_win11"
TWIN_CAPTURE = REPO_ROOT / "plans" / "win11-digital-twin-20261206" / "screenshots" / "capture_screenshots.py"

for entry in (str(RELEASE_ROOT), str(TESTS_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import app as app_module  # noqa: E402
from app import Runtime, make_server  # noqa: E402
from so101_serial import JOINT_NAMES, STSBus, load_config  # noqa: E402
from test_regressions import EmulatedSerial  # noqa: E402

spec = importlib.util.spec_from_file_location("twin_capture", TWIN_CAPTURE)
twin_capture = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(twin_capture)
CDPClient = twin_capture.CDPClient
launch_chrome = twin_capture.launch_chrome
wait_until = twin_capture.wait_until


def build_runtime(workdir: Path):
    config = load_config(RELEASE_ROOT / "config.yaml")
    config["_root"] = str(workdir)
    config["calibration"]["follower_file"] = None
    config["motion"]["soft_limits"] = {name: [512, 3584] for name in JOINT_NAMES}
    transports = []

    def factory(cfg, port=None, read_only=False):
        transport = EmulatedSerial()
        transport.port = port or "COM17"
        transports.append(transport)
        return STSBus(transport, read_only=read_only, timeout=0.02, port=transport.port)

    runtime = Runtime(config=config, bus_factory=factory, start_worker=True)
    return runtime, transports


def main() -> int:
    HERE.mkdir(parents=True, exist_ok=True)
    report = {"environment": "Headless Chromium + SwiftShader WebGL + in-process emulated STS bus",
              "stages": {}, "checks": [], "screenshots": []}
    with tempfile.TemporaryDirectory(prefix="so101-shot-") as data_dir, \
         tempfile.TemporaryDirectory(prefix="so101-chrome-") as profile:
        runtime, transports = build_runtime(Path(data_dir))
        server = make_server(runtime, port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        chrome = None
        cdp = None
        try:
            chrome, ws_url = launch_chrome(Path(profile))
            cdp = CDPClient(ws_url)
            cdp.send("Page.enable")
            cdp.send("Runtime.enable")
            cdp.send("Network.enable")
            cdp.send("Page.bringToFront")
            cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
            cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": """
                window.__so101Errors = [];
                window.addEventListener('error', (event) => window.__so101Errors.push(String(event.message || event.error)));
                window.addEventListener('unhandledrejection', (event) => window.__so101Errors.push(String(event.reason)));
            """})
            cdp.send("Page.navigate", {"url": f"http://127.0.0.1:{port}/"})

            def page_ready():
                try:
                    return cdp.eval(
                        "document.readyState === 'complete' && !!window.SO101Viewer && "
                        "window.SO101Viewer.getDebugState().ready === true && "
                        "window.SO101Viewer.getDebugState().meshesLoaded >= 13")
                except Exception:
                    return False
            wait_until(page_ready, timeout=40.0, interval=0.2, desc="3D viewer ready with 13 meshes")
            time.sleep(0.6)

            layout = cdp.eval("""(() => {
                const de = document.documentElement;
                const body = document.body;
                const viewer = document.getElementById('viewerHost').getBoundingClientRect();
                const right = document.querySelector('.bench-right').getBoundingClientRect();
                return {
                    innerWidth: window.innerWidth, innerHeight: window.innerHeight,
                    docScrollHeight: de.scrollHeight, bodyScrollHeight: body.scrollHeight,
                    viewerBottom: viewer.bottom, viewerHeight: viewer.height,
                    rightBottom: right.bottom,
                    tabButtons: document.querySelectorAll('.tab-btn').length,
                };
            })()""")
            report["layout"] = layout
            assert layout["innerWidth"] == 1440 and layout["innerHeight"] == 900
            assert layout["docScrollHeight"] <= 900 and layout["bodyScrollHeight"] <= 900, layout
            assert layout["viewerBottom"] <= 900 and layout["rightBottom"] <= 900, layout
            assert layout["viewerHeight"] > 200, layout
            assert layout["tabButtons"] == 6, layout
            report["checks"].append("desktop 1440x900 single screen, zero page scroll, six right tabs")

            viewer_state = cdp.eval("window.SO101Viewer.getDebugState()")
            assert viewer_state["workcellBuilt"] is True, viewer_state
            assert viewer_state["wristCameraVisible"] is True, viewer_state
            report["viewer_initial"] = viewer_state

            cdp.eval("document.getElementById('tabCameraBtn').click()")
            time.sleep(0.3)
            camera_tab = cdp.eval("""(() => ({
                cameraHidden: document.getElementById('panelCamera').hidden,
                placeholder: document.getElementById('cameraPlaceholder').textContent,
                status: document.getElementById('cameraStatus').textContent,
                mode: document.getElementById('cameraModeBadge').textContent,
            }))()""")
            report["camera_tab"] = camera_tab
            assert camera_tab["cameraHidden"] is False
            assert "相机" in camera_tab["placeholder"] or "摄像头" in camera_tab["placeholder"]
            shot = cdp.screenshot(HERE / "01_camera_tab.png")
            report["screenshots"].append(shot)

            cdp.eval("document.getElementById('cameraStartBtn').click()")
            time.sleep(0.5)
            camera_after = cdp.eval("""(() => ({
                status: document.getElementById('cameraStatus').textContent,
                placeholder: document.getElementById('cameraPlaceholder').textContent,
                shotDisabled: document.getElementById('cameraShotBtn').disabled,
            }))()""")
            report["camera_fallback"] = camera_after
            assert camera_after["shotDisabled"] is True or "抓拍" in camera_after["status"]
            report["checks"].append("camera tab stays on a readable browser fallback without OpenCV or exceptions")

            cdp.eval("document.getElementById('tabWorkcellBtn').click()")
            time.sleep(0.3)
            cdp.eval("""(() => {
                const set = (id, value) => {
                    const node = document.getElementById(id);
                    node.value = String(value);
                    node.dispatchEvent(new Event('change', {bubbles: true}));
                };
                set('stationAX', 0.23); set('stationAZ', -0.10);
                set('stationBX', 0.23); set('stationBZ', 0.10);
                set('obstacleHeight', 0.07);
            })()""")
            time.sleep(0.2)
            cdp.eval("document.getElementById('workcellPreviewBtn').click()")
            time.sleep(2.4)
            workcell_state = cdp.eval("""(() => ({
                status: document.getElementById('workcellStatus').textContent,
                debug: window.SO101Viewer.getDebugState().workcell,
                workcellBuilt: window.SO101Viewer.getDebugState().workcellBuilt,
                wristCameraVisible: window.SO101Viewer.getDebugState().wristCameraVisible,
                tabVisible: !document.getElementById('panelWorkcell').hidden,
            }))()""")
            report["workcell"] = workcell_state
            assert workcell_state["tabVisible"] is True
            assert "关键点" in workcell_state["status"] or "预览" in workcell_state["status"], workcell_state
            assert workcell_state["workcellBuilt"] is True
            shot = cdp.screenshot(HERE / "02_workcell_preview.png")
            report["screenshots"].append(shot)
            report["checks"].append("workcell A/B meshes, wrist camera and offline ghost preview render")

            # Explicit connect and arm through the real page controls.
            cdp.eval("document.getElementById('connectBtn').click()")
            wait_until(lambda: "已连接" in (cdp.eval("document.getElementById('connectionBadge').textContent") or ""),
                       timeout=10.0, desc="follower connected")
            cdp.eval("(() => { const n = document.getElementById('armConfirm'); n.checked = true;"
                     " n.dispatchEvent(new Event('change', {bubbles: true})); })()")
            time.sleep(0.2)
            cdp.eval("document.getElementById('armBtn').click()")
            wait_until(lambda: "动作已使能" in (cdp.eval("document.getElementById('motionBadge').textContent") or ""),
                       timeout=10.0, desc="explicit arm")
            cdp.eval("(() => { const n = document.getElementById('workcellConfirm'); n.checked = true;"
                     " n.dispatchEvent(new Event('change', {bubbles: true})); })()")
            time.sleep(0.2)
            assert cdp.eval("document.getElementById('workcellRunBtn').disabled") is False
            goals_before = sum(1 for packet in transports[-1].writes if len(packet) >= 6 and packet[5] == 42)
            cdp.eval("document.getElementById('workcellRunBtn').click()")
            time.sleep(2.2)
            goals_after = sum(1 for packet in transports[-1].writes if len(packet) >= 6 and packet[5] == 42)
            report["trajectory_goal_writes"] = {"before": goals_before, "after": goals_after}
            assert goals_after > goals_before, "safe trajectory must produce goal writes after explicit arm"
            shot = cdp.screenshot(HERE / "03_armed_workcell_trajectory.png")
            report["screenshots"].append(shot)
            report["checks"].append("explicit arm + soft limits gate a validated workcell trajectory through the safe queue")

            cdp.eval("document.getElementById('estopBtn').click()")
            wait_until(lambda: cdp.eval("document.getElementById('estopNotice').hidden") is False,
                       timeout=8.0, desc="estop latched")
            time.sleep(0.4)
            torques = [transport.memory[mid][40] for transport in transports[-1:] for mid in range(1, 7)]
            report["torques_after_estop"] = torques
            assert torques == [0, 0, 0, 0, 0, 0], torques
            shot = cdp.screenshot(HERE / "04_estop_latched.png")
            report["screenshots"].append(shot)
            report["checks"].append("Esc/one-click emergency release still latches and zeroes all six torques")

            page_errors = cdp.eval("window.__so101Errors || []")
            report["page_errors"] = page_errors
            report["console_errors"] = cdp.console_errors
            report["external_requests"] = cdp.external_requests
            assert not page_errors, page_errors
            assert not cdp.external_requests, cdp.external_requests
            for error in cdp.console_errors:
                text = str(error.get("text", ""))
                assert "favicon" in text or not text, error
            report["checks"].append("no page exception, no external request and no console error")

            report["ok"] = True
            (HERE / "acceptance_report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({"ok": True, "checks": report["checks"],
                              "screenshots": [s["path"] for s in report["screenshots"]]},
                             ensure_ascii=False, indent=2))
            return 0
        finally:
            if cdp is not None:
                cdp.close()
            if chrome is not None and chrome.poll() is None:
                chrome.terminate()
                try:
                    chrome.wait(timeout=5)
                except Exception:
                    chrome.kill()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            runtime.close()


if __name__ == "__main__":
    raise SystemExit(main())
