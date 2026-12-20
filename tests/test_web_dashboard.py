"""API, WebSocket, and headless Chromium browser tests for Phase 4 Local Web Dashboard."""

from __future__ import annotations

import io
import os
import socket
import threading
import time
import wave
from pathlib import Path

import numpy as np
import pytest

fastapi = pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")
from fastapi.testclient import TestClient  # noqa: E402

from sonicshield_lab.cli import main as cli_main  # noqa: E402
from sonicshield_lab.config import SonicShieldConfig, load_config  # noqa: E402
from sonicshield_lab.core.modem import MODE_PRESETS, synthesize_fsk_samples  # noqa: E402
from sonicshield_lab.web.app import create_app  # noqa: E402
from sonicshield_lab.web.service import DashboardEngine, is_loopback_host  # noqa: E402


def _make_wav_bytes(samples: np.ndarray, sample_rate: int = 48000) -> bytes:
    pcm16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


def test_loopback_detection_and_config_web_section(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("0.0.0.0") is False
    assert is_loopback_host("192.168.1.25") is False

    cfg_path = tmp_path / "web_cfg.toml"
    cfg_path.write_text('[web]\nhost = "127.0.0.1"\nport = 8999\n', encoding="utf-8")
    cfg = load_config(cfg_path, apply_env=False)
    assert cfg.web.host == "127.0.0.1"
    assert cfg.web.port == 8999

    monkeypatch.setenv("SONICSHIELD_WEB_PORT", "9101")
    cfg_env = load_config(cfg_path, apply_env=True)
    assert cfg_env.web.port == 9101

    bad = SonicShieldConfig()
    bad.web.port = 70000
    with pytest.raises(ValueError, match="web.port"):
        bad.validate()


def test_static_assets_csp_and_no_cdn() -> None:
    engine = DashboardEngine()
    app = create_app(engine)
    client = TestClient(app)

    res = client.get("/")
    assert res.status_code == 200
    html = res.text
    assert "http://" not in html and "https://" not in html
    assert res.headers["x-content-type-options"] == "nosniff"
    assert res.headers["x-frame-options"] == "DENY"
    assert "script-src 'self'" in res.headers["content-security-policy"]

    for asset in ("react.production.min.js", "react-dom.production.min.js", "styles.css", "app.js"):
        asset_res = client.get(f"/static/{asset}")
        assert asset_res.status_code == 200
        assert len(asset_res.content) > 100
        if asset in ("styles.css", "app.js"):
            body = asset_res.text
            assert "https://" not in body and "http://" not in body

    assert client.get("/static/missing.js").status_code == 404
    assert client.get("/static/%2e%2e%2fconfig.py").status_code == 404


def test_api_profile_tx_demo_check_wav_and_ws() -> None:
    engine = DashboardEngine()
    app = create_app(engine)
    client = TestClient(app)

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["loopback_only"] is True

    # Profile switch
    prof_res = client.post("/api/profile", json={"profile": "robust"})
    assert prof_res.status_code == 200
    assert prof_res.json()["bit_ms"] == 100
    assert prof_res.json()["fec"] is True

    # Link check (loopback)
    chk_res = client.post("/api/check", json={"mode": "both", "loopback": True})
    assert chk_res.status_code == 200
    chk_data = chk_res.json()
    assert len(chk_data["bands"]) == 2
    assert all("GOOD" in row["verdict"] for row in chk_data["bands"])

    # Ultrasonic FEC dropout demo triggers active RS repair
    demo_fec = client.post("/api/demo", json={"sample": "high_fec_demo"})
    assert demo_fec.status_code == 200
    assert demo_fec.json()["decoded"] >= 1
    history = client.get("/api/history").json()
    assert history["messages"][0]["text"] == "REED_SOLOMON_FIX"
    assert history["messages"][0]["integrity"] == "OK+FEC"
    assert history["messages"][0]["fec_corrected"] > 0

    # Rogue FSK alert sim triggers generic_fsk alert
    demo_atk = client.post("/api/demo", json={"sample": "attack_sim"})
    assert demo_atk.status_code == 200
    assert demo_atk.json()["alerts"] >= 1
    alerts = client.get("/api/history").json()["alerts"]
    assert any(a["source"] == "generic_fsk" for a in alerts)

    # Explicit TX loopback
    tx_res = client.post(
        "/api/tx",
        json={"text": "WEB_LOOPBACK_42", "mode": "audible", "loopback_only": True},
    )
    assert tx_res.status_code == 200
    assert tx_res.json()["decoded_count"] >= 1
    msgs = client.get("/api/history").json()["messages"]
    assert any(m["direction"] == "RX" and m["text"] == "WEB_LOOPBACK_42" for m in msgs)

    # WAV upload decode + hostile invalid WAV rejection
    wav_sig = synthesize_fsk_samples(b"UPLOAD_WAV_OK", MODE_PRESETS["audible"], bit_ms=50, fec=True)
    wav_bytes = _make_wav_bytes(wav_sig)
    up_ok = client.post("/api/wav/upload", files={"file": ("clip.wav", wav_bytes, "audio/wav")})
    assert up_ok.status_code == 200
    assert up_ok.json()["decoded"] >= 1

    up_bad = client.post("/api/wav/upload", files={"file": ("bad.wav", b"not-a-wav-file", "audio/wav")})
    assert up_bad.status_code == 400

    # Spoofed huge nframes header rejected safely without OOM
    spoof_buf = bytearray(wav_bytes[:44])
    # overwrite data chunk size + nframes bytes
    spoof_buf[40:44] = (0x7FFFFFF0).to_bytes(4, "little")
    up_huge = client.post("/api/wav/upload", files={"file": ("huge.wav", bytes(spoof_buf), "audio/wav")})
    assert up_huge.status_code == 400

    # WebSocket snapshot, ping/pong, and live telemetry push
    with client.websocket_connect("/ws/live") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot"
        ws.send_json({"type": "ping"})
        pong = ws.receive_json()
        assert pong == {"type": "pong"}

        sig = synthesize_fsk_samples(b"WS_STREAM_99", MODE_PRESETS["audible"], bit_ms=50, fec=True)
        engine.process_pcm(sig, broadcast=True, flush_after=True)
        saw_msg = False
        for _ in range(150):
            ev = ws.receive_json()
            if ev.get("type") == "telemetry" and ev.get("new_messages"):
                if any(m["text"] == "WS_STREAM_99" for m in ev["new_messages"]):
                    saw_msg = True
                    break
            elif ev.get("type") == "snapshot" and any(
                m["text"] == "WS_STREAM_99" for m in ev.get("messages", [])
            ):
                saw_msg = True
                break
        assert saw_msg is True

    # Clear history
    cleared = client.post("/api/history/clear")
    assert cleared.status_code == 200
    assert cleared.json()["messages"] == []
    assert cleared.json()["alerts"] == []


def test_cli_web_help_runs() -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli_main(["web", "--help"])
    assert exc_info.value.code == 0


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_browser_e2e_dashboard_flow() -> None:
    """Drive the real React + Canvas UI in headless Chromium when installed."""
    selenium = pytest.importorskip("selenium")
    del selenium
    chromium = Path("/usr/bin/chromium")
    chromedriver = Path("/usr/bin/chromedriver")
    if not (chromium.exists() and chromedriver.exists() and os.access(chromedriver, os.X_OK)):
        pytest.skip("Headless Chromium/chromedriver not available")

    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    port = _free_loopback_port()
    engine = DashboardEngine(host="127.0.0.1")
    app = create_app(engine)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 10.0
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started

        opts = Options()
        opts.binary_location = str(chromium)
        opts.add_argument("--headless=new")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--window-size=1280,860")
        opts.set_capability("goog:loggingPrefs", {"browser": "ALL"})

        driver = webdriver.Chrome(service=Service(str(chromedriver)), options=opts)
        try:
            wait = WebDriverWait(driver, 10)
            driver.get(f"http://127.0.0.1:{port}/")

            # Wait for React mount + live WebSocket
            wait.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, "h1.brand-title"), "SONICSHIELD LAB"))
            wait.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, "[data-testid='ws-badge']"), "LIVE WS"))

            # Zero horizontal overflow at desktop projector width
            overflow_desktop = driver.execute_script(
                "return document.documentElement.scrollWidth > window.innerWidth;"
            )
            assert overflow_desktop is False

            # Click Robust profile
            driver.find_element(By.CSS_SELECTOR, "[data-testid='profile-btn-robust']").click()
            wait.until(
                EC.text_to_be_present_in_element(
                    (By.CSS_SELECTOR, "[data-testid='profile-badge']"), "ROBUST · 100ms · FEC ON"
                )
            )

            # Run Link Check (Loopback)
            driver.find_element(By.CSS_SELECTOR, "[data-testid='check-btn']").click()
            wait.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, "[data-testid='check-result']"), "GOOD"))

            # Inject Ultrasonic FEC dropout demo & confirm spotlight + OK+FEC history
            driver.find_element(By.CSS_SELECTOR, "[data-testid='demo-fec-btn']").click()
            wait.until(
                EC.text_to_be_present_in_element(
                    (By.CSS_SELECTOR, "[data-testid='spotlight-payload']"), "REED_SOLOMON_FIX"
                )
            )
            wait.until(
                EC.text_to_be_present_in_element((By.CSS_SELECTOR, "[data-testid='history-list']"), "OK+FEC")
            )

            # Explicit manual TX loopback
            tx_input = driver.find_element(By.CSS_SELECTOR, "[data-testid='tx-input']")
            tx_input.clear()
            tx_input.send_keys("CLASSROOM_OK")
            driver.find_element(By.CSS_SELECTOR, "[data-testid='tx-submit-btn']").click()
            wait.until(
                EC.text_to_be_present_in_element(
                    (By.CSS_SELECTOR, "[data-testid='history-list']"), "CLASSROOM_OK"
                )
            )

            # Trigger Rogue FSK Alert Sim
            driver.find_element(By.CSS_SELECTOR, "[data-testid='demo-attack-btn']").click()
            wait.until(
                EC.text_to_be_present_in_element((By.CSS_SELECTOR, "[data-testid='alerts-list']"), "generic_fsk")
            )

            # Confirm canvases rendered non-blank pixels
            has_pixels = driver.execute_script(
                """
                const c = document.querySelector('canvas.viz-canvas');
                const ctx = c.getContext('2d');
                const data = ctx.getImageData(0, 0, c.width, c.height).data;
                for (let i = 0; i < data.length; i += 4) {
                  if (data[i] > 10 || data[i+1] > 10 || data[i+2] > 10) return true;
                }
                return false;
                """
            )
            assert has_pixels is True

            # Narrower tablet/stage width 800x600 overflow check
            driver.set_window_size(800, 600)
            overflow_narrow = driver.execute_script(
                "return document.documentElement.scrollWidth > window.innerWidth;"
            )
            assert overflow_narrow is False

            # Zero SEVERE console errors
            logs = driver.get_log("browser")
            severe = [entry for entry in logs if entry.get("level") == "SEVERE"]
            assert severe == []
        finally:
            driver.quit()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
