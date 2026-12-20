(function () {
  "use strict";

  const React = window.React;
  const ReactDOM = window.ReactDOM;
  const h = React.createElement;

  const MAX_WATERFALL_ROWS = 90;
  const MAX_HZ = 22500;
  const MARKERS = [
    { hz: 1800, label: "1.8k", color: "#29d9f5" },
    { hz: 2600, label: "2.6k", color: "#29d9f5" },
    { hz: 16200, label: "16.2k", color: "#00e676" },
    { hz: 17200, label: "17.2k", color: "#00e676" },
  ];

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `HTTP ${res.status}`);
    }
    return data;
  }

  function heatColor(db) {
    // Map -95..0 dBFS to obsidian -> emerald -> cyan -> amber -> bright white
    const t = Math.max(0, Math.min(1, (db + 95) / 95));
    if (t < 0.25) {
      const k = t / 0.25;
      return `rgb(${Math.round(5 + 8 * k)}, ${Math.round(10 + 38 * k)}, ${Math.round(8 + 26 * k)})`;
    }
    if (t < 0.55) {
      const k = (t - 0.25) / 0.30;
      return `rgb(${Math.round(13 - 13 * k)}, ${Math.round(48 + 165 * k)}, ${Math.round(34 + 78 * k)})`;
    }
    if (t < 0.82) {
      const k = (t - 0.55) / 0.27;
      return `rgb(${Math.round(255 * k)}, ${Math.round(213 - 30 * k)}, ${Math.round(112 - 112 * k)})`;
    }
    const k = (t - 0.82) / 0.18;
    return `rgb(255, ${Math.round(183 + 72 * k)}, ${Math.round(240 * k)})`;
  }

  function drawSpectrum(canvas, bins) {
    if (!canvas || !bins || bins.length === 0) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const height = canvas.height;
    ctx.fillStyle = "#040706";
    ctx.fillRect(0, 0, w, height);

    // Subtle dB grid lines
    ctx.strokeStyle = "#14221b";
    ctx.lineWidth = 1;
    for (let g = 1; g < 4; g += 1) {
      const y = Math.round((height * g) / 4) + 0.5;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
      ctx.stroke();
    }

    const barW = w / bins.length;
    for (let i = 0; i < bins.length; i += 1) {
      const norm = Math.max(0.02, Math.min(1, (bins[i] + 95) / 95));
      const bh = Math.round(norm * (height - 20));
      const x = i * barW;
      const y = height - 16 - bh;
      ctx.fillStyle = norm > 0.72 ? "#ffb300" : norm > 0.42 ? "#00e676" : "#1f7a53";
      ctx.fillRect(x + 1, y, Math.max(1, barW - 2), bh);
    }

    // Carrier frequency markers (staggered vertically so adjacent 1.8k/2.6k & 16.2k/17.2k labels never collide)
    ctx.font = "11px monospace";
    MARKERS.forEach((m, idx) => {
      const mx = Math.round((m.hz / MAX_HZ) * w) + 0.5;
      ctx.strokeStyle = m.color;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(mx, 0);
      ctx.lineTo(mx, height - 16);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = m.color;
      const labelY = idx % 2 === 0 ? 12 : 25;
      ctx.fillText(m.label, Math.min(w - 42, mx + 4), labelY);
    });

    ctx.fillStyle = "#7e9a8d";
    ctx.fillText("0 kHz", 4, height - 4);
    ctx.fillText("11 kHz", Math.round(w * 0.48), height - 4);
    ctx.fillText("22.5 kHz", w - 58, height - 4);
  }

  function drawWaterfall(canvas, historyRows) {
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const height = canvas.height;
    ctx.fillStyle = "#040706";
    ctx.fillRect(0, 0, w, height);

    if (!historyRows || historyRows.length === 0) return;
    const rowH = height / MAX_WATERFALL_ROWS;
    for (let r = 0; r < historyRows.length; r += 1) {
      const row = historyRows[r];
      const cellW = w / row.length;
      const y = r * rowH;
      for (let c = 0; c < row.length; c += 1) {
        ctx.fillStyle = heatColor(row[c]);
        ctx.fillRect(c * cellW, y, Math.ceil(cellW), Math.ceil(rowH));
      }
    }

    ctx.strokeStyle = "rgba(41, 217, 245, 0.35)";
    ctx.lineWidth = 1;
    for (const m of MARKERS) {
      const mx = Math.round((m.hz / MAX_HZ) * w) + 0.5;
      ctx.beginPath();
      ctx.moveTo(mx, 0);
      ctx.lineTo(mx, height);
      ctx.stroke();
    }
  }

  function mergeById(incoming, existing) {
    if (!incoming || incoming.length === 0) return existing;
    const seen = new Set(existing.map((item) => item.id));
    const uniqueNew = incoming.slice().reverse().filter((item) => !seen.has(item.id));
    return [...uniqueNew, ...existing].slice(0, 100);
  }

  function integrityPillClass(integrity) {
    if (integrity === "OK" || integrity === "AUTHENTIC" || integrity === "SENT") return "pill pill-ok";
    if (integrity === "OK+FEC") return "pill pill-warn";
    if (integrity === "ERR" || integrity === "UNVERIFIED" || integrity === "REPLAY") return "pill pill-err";
    return "pill";
  }

  function App() {
    const [state, setState] = React.useState(null);
    const [wsStatus, setWsStatus] = React.useState("CONNECTING");
    const [busy, setBusy] = React.useState(false);
    const [feedback, setFeedback] = React.useState(null);

    const [txText, setTxText] = React.useState("HELLO CLASS 2026");
    const [txMode, setTxMode] = React.useState("audible");
    const [txLoopback, setTxLoopback] = React.useState(true);

    const spectrumCanvasRef = React.useRef(null);
    const waterfallCanvasRef = React.useRef(null);
    const waterfallRowsRef = React.useRef([]);
    const wavInputRef = React.useRef(null);

    const applyTelemetry = React.useCallback((msg) => {
      if (!msg) return;
      if (msg.spectrum_db && msg.spectrum_db.length > 0) {
        waterfallRowsRef.current.unshift(msg.spectrum_db);
        if (waterfallRowsRef.current.length > MAX_WATERFALL_ROWS) {
          waterfallRowsRef.current.length = MAX_WATERFALL_ROWS;
        }
        drawSpectrum(spectrumCanvasRef.current, msg.spectrum_db);
        drawWaterfall(waterfallCanvasRef.current, waterfallRowsRef.current);
      }

      if (msg.type === "snapshot") {
        setState(msg);
        return;
      }

      if (msg.type === "telemetry") {
        setState((prev) => {
          if (!prev) return prev;
          const nextMsgs = mergeById(msg.new_messages, prev.messages || []);
          const nextAlerts = mergeById(msg.new_alerts, prev.alerts || []);
          return {
            ...prev,
            profile: msg.profile,
            mode: msg.mode,
            bit_ms: msg.bit_ms,
            fec: msg.fec,
            scan: msg.scan,
            level_db: msg.level_db,
            peak_db: msg.peak_db,
            level_warn: msg.level_warn,
            status: msg.status,
            active_mode: msg.active_mode,
            partial_text: msg.partial_text,
            byte_index: msg.byte_index,
            expected_len: msg.expected_len,
            last_payload: msg.last_payload,
            last_integrity: msg.last_integrity,
            last_badge: msg.last_badge,
            spectrum_db: msg.spectrum_db,
            bands: msg.bands,
            monitor_bands: msg.monitor_bands,
            capture_running: msg.capture_running,
            messages: nextMsgs,
            alerts: nextAlerts,
          };
        });
      }
    }, []);

    const refreshState = React.useCallback(async () => {
      try {
        const res = await fetch("/api/state");
        if (res.ok) {
          const snap = await res.json();
          applyTelemetry(snap);
        }
      } catch (err) {
        setFeedback({ kind: "err", text: String(err) });
      }
    }, [applyTelemetry]);

    React.useEffect(() => {
      let active = true;
      let ws = null;
      let reconnectTimer = null;

      refreshState();

      function connect() {
        if (!active) return;
        const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
        ws = new window.WebSocket(`${proto}//${window.location.host}/ws/live`);
        ws.onopen = () => {
          if (active) setWsStatus("LIVE WS");
        };
        ws.onmessage = (ev) => {
          if (!active) return;
          try {
            const parsed = JSON.parse(ev.data);
            applyTelemetry(parsed);
          } catch (_err) {
            // ignore malformed JSON frames
          }
        };
        ws.onclose = () => {
          if (!active) return;
          setWsStatus("RECONNECTING");
          reconnectTimer = window.setTimeout(connect, 1500);
        };
      }

      connect();
      const pingId = window.setInterval(() => {
        if (ws && ws.readyState === window.WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "ping" }));
        }
      }, 15000);

      return () => {
        active = false;
        window.clearInterval(pingId);
        if (reconnectTimer) window.clearTimeout(reconnectTimer);
        if (ws) ws.close();
      };
    }, [applyTelemetry, refreshState]);

    async function runAction(fn) {
      setBusy(true);
      setFeedback(null);
      try {
        await fn();
        await refreshState();
      } catch (err) {
        setFeedback({ kind: "err", text: err.message || String(err) });
      } finally {
        setBusy(false);
      }
    }

    if (!state) {
      return h(
        "main",
        { className: "boot-fallback" },
        h("h1", null, "SonicShield Lab"),
        h("p", null, "Connecting to local DSP engine...")
      );
    }

    const spotlightClass = `spotlight state-${(state.status || "listening").toLowerCase()}`;
    const levelPct = Math.max(0, Math.min(100, Math.round(((state.level_db + 72) / 72) * 100)));
    const spotlightHeadline =
      state.status === "SYNC_LOCKED"
        ? `DECODING [${state.byte_index}/${state.expected_len || "?"} B]: ${state.partial_text || "..."}`
        : state.last_payload || "Waiting for acoustic carrier or offline demo stimulus...";

    return h(
      "div",
      { className: "shell" },

      // Top Header
      h(
        "header",
        { className: "topbar" },
        h(
          "div",
          { className: "brand" },
          h("h1", { className: "brand-title" }, "SONICSHIELD LAB // ACOUSTIC MONITOR & DECODER"),
          h(
            "p",
            { className: "brand-sub" },
            `v${state.version} · Educational Air-Gap Defense Workbench · Bind ${state.host}`
          )
        ),
        h(
          "div",
          { className: "pill-row" },
          h(
            "span",
            { className: state.loopback_only ? "pill pill-ok" : "pill pill-warn" },
            state.loopback_only ? "127.0.0.1 LOCAL ONLY" : `HOST ${state.host}`
          ),
          h(
            "span",
            { className: wsStatus === "LIVE WS" ? "pill pill-cyan" : "pill pill-warn", "data-testid": "ws-badge" },
            wsStatus
          ),
          h(
            "span",
            { className: "pill", "data-testid": "profile-badge" },
            `${String(state.profile).toUpperCase()} · ${state.bit_ms}ms · ${state.fec ? "FEC ON" : "v1"}`
          )
        )
      ),

      // Projector Spotlight Banner
      h(
        "section",
        { className: spotlightClass, "aria-live": "polite", "data-testid": "spotlight-banner" },
        h("div", { className: "state-badge", "data-testid": "state-badge" }, state.status || "LISTENING"),
        h(
          "div",
          { className: "payload-area" },
          h("p", { className: "payload-text", "data-testid": "spotlight-payload" }, spotlightHeadline),
          h(
            "div",
            { className: "payload-meta" },
            h("span", null, `Band: ${state.active_mode ? state.active_mode.toUpperCase() : state.mode.toUpperCase()}`),
            h("span", null, `Scan: ${state.scan.toUpperCase()}`),
            state.last_badge ? h("span", null, state.last_badge) : null
          )
        )
      ),

      feedback
        ? h(
            "div",
            { className: `status-note ${feedback.kind === "err" ? "err" : ""}`, role: "alert" },
            feedback.text
          )
        : null,

      // Spectrum + Waterfall Canvases
      h(
        "section",
        { className: "grid-2" },
        h(
          "article",
          { className: "panel" },
          h(
            "div",
            { className: "panel-head" },
            h("h2", { className: "panel-title" }, "Live Frequency Spectrum (0 - 22.5 kHz)"),
            h("span", { className: "panel-sub tabular" }, `${state.sample_rate} Hz`)
          ),
          h(
            "div",
            { className: "canvas-wrap" },
            h("canvas", {
              ref: spectrumCanvasRef,
              className: "viz-canvas",
              width: 640,
              height: 190,
              "aria-label": "Real-time acoustic frequency spectrum",
            })
          ),
          h(
            "div",
            { className: "meter-row" },
            h("span", { className: "tabular" }, `LEVEL ${state.level_db.toFixed(1)} dBFS`),
            h("div", { className: "meter-track" }, h("div", { className: "meter-fill", style: { width: `${levelPct}%` } })),
            h("span", { className: "tabular" }, `PK ${state.peak_db.toFixed(1)} dB`),
            state.level_warn ? h("span", { className: "pill pill-err" }, state.level_warn) : null
          )
        ),
        h(
          "article",
          { className: "panel" },
          h(
            "div",
            { className: "panel-head" },
            h("h2", { className: "panel-title" }, "Acoustic Waterfall"),
            h("span", { className: "panel-sub" }, "Markers: 1.8k/2.6k Audible · 16.2k/17.2k Ultrasonic")
          ),
          h(
            "div",
            { className: "canvas-wrap" },
            h("canvas", {
              ref: waterfallCanvasRef,
              className: "viz-canvas",
              width: 640,
              height: 190,
              "aria-label": "Scrolling acoustic spectrogram waterfall",
            })
          ),
          h(
            "div",
            { className: "band-strip" },
            (state.bands || []).map((b) =>
              h(
                "div",
                { className: "band-card", key: b.name },
                h("strong", null, `${b.name.toUpperCase()} (${Math.round(b.f0_hz)}/${Math.round(b.f1_hz)} Hz)`),
                h(
                  "div",
                  { className: "tabular" },
                  `State: ${b.state} · SNR ${b.snr.toFixed(1)}x (f0 ${b.snr0.toFixed(1)} / f1 ${b.snr1.toFixed(1)})`
                )
              )
            )
          )
        )
      ),

      // Control Deck: Profile Selector, Explicit TX, Calibration/Demos
      h(
        "section",
        { className: "grid-controls" },

        // Profile & Monitor Config
        h(
          "article",
          { className: "panel" },
          h(
            "div",
            { className: "panel-head" },
            h("h2", { className: "panel-title" }, "Profile & Monitor Config"),
            h("span", { className: "panel-sub" }, "DSP Tuning")
          ),
          h(
            "div",
            { className: "btn-group", role: "group", "aria-label": "Signal reliability profiles" },
            ["fast", "standard", "robust"].map((prof) =>
              h(
                "button",
                {
                  key: prof,
                  type: "button",
                  className: `btn ${state.profile === prof ? "btn-active" : ""}`,
                  disabled: busy,
                  "data-testid": `profile-btn-${prof}`,
                  onClick: () => runAction(() => postJson("/api/profile", { profile: prof })),
                },
                prof === "fast"
                  ? "Fast (30ms v1)"
                  : prof === "standard"
                  ? "Standard (50ms FEC)"
                  : "Robust (100ms FEC)"
              )
            )
          ),
          h(
            "div",
            { className: "form-row" },
            h(
              "label",
              { className: "field-label" },
              "RX Band Mode",
              h(
                "select",
                {
                  className: "select",
                  value: state.mode,
                  disabled: busy,
                  "data-testid": "mode-select",
                  onChange: (e) => runAction(() => postJson("/api/profile", { mode: e.target.value })),
                },
                h("option", { value: "auto" }, "Auto (High + Audible)"),
                h("option", { value: "audible" }, "Audible (1.8 / 2.6 kHz)"),
                h("option", { value: "high" }, "Near-Silent (16.2 / 17.2 kHz)")
              )
            ),
            h(
              "label",
              { className: "field-label" },
              "IDS Monitor Scope",
              h(
                "select",
                {
                  className: "select",
                  value: state.scan,
                  disabled: busy,
                  "data-testid": "scan-select",
                  onChange: (e) => runAction(() => postJson("/api/profile", { scan: e.target.value })),
                },
                h("option", { value: "all" }, "All Bands (0.8 - 22.5 kHz)"),
                h("option", { value: "audible" }, "Audible Only"),
                h("option", { value: "ultrasonic" }, "Ultrasonic Only")
              )
            )
          ),
          h(
            "div",
            { className: "btn-group" },
            h(
              "button",
              {
                type: "button",
                className: `btn ${state.capture_running ? "btn-amber" : "btn-cyan"}`,
                disabled: busy,
                "data-testid": "capture-btn",
                onClick: () =>
                  runAction(() =>
                    postJson("/api/capture", { action: state.capture_running ? "stop" : "start" })
                  ),
              },
              state.capture_running ? `Stop Mic (${state.capture_source})` : "Start Live Mic Capture"
            ),
            h(
              "button",
              {
                type: "button",
                className: "btn",
                disabled: busy,
                "data-testid": "check-btn",
                onClick: () =>
                  runAction(() => postJson("/api/check", { mode: "both", loopback: !state.capture_running })),
              },
              state.capture_running ? "Link Check (Live Mic)" : "Link Check (Loopback)"
            )
          ),
          state.capture_error
            ? h("div", { className: "status-note err" }, `Mic: ${state.capture_error}`)
            : null
        ),

        // Explicit User-Triggered Transmit
        h(
          "article",
          { className: "panel" },
          h(
            "div",
            { className: "panel-head" },
            h("h2", { className: "panel-title" }, "Manual Transmit (Explicit Action)"),
            h("span", { className: "panel-sub" }, "Safe Demo TX")
          ),
          h(
            "label",
            { className: "field-label" },
            "Demo Payload (UTF-8)",
            h("input", {
              type: "text",
              className: "input",
              value: txText,
              maxLength: 240,
              "data-testid": "tx-input",
              onChange: (e) => setTxText(e.target.value),
            })
          ),
          h(
            "div",
            { className: "form-row" },
            h(
              "label",
              { className: "field-label" },
              "TX Frequency Band",
              h(
                "select",
                {
                  className: "select",
                  value: txMode,
                  onChange: (e) => setTxMode(e.target.value),
                },
                h("option", { value: "audible" }, "Audible (1800 / 2600 Hz)"),
                h("option", { value: "high" }, "Near-Silent (16200 / 17200 Hz)")
              )
            ),
            h(
              "label",
              { className: "field-label" },
              "Path",
              h(
                "select",
                {
                  className: "select",
                  value: txLoopback ? "loopback" : "speaker",
                  onChange: (e) => setTxLoopback(e.target.value === "loopback"),
                },
                h("option", { value: "loopback" }, "Offline Loopback (No Speaker)"),
                h("option", { value: "speaker" }, "Physical Speaker Out")
              )
            )
          ),
          h(
            "div",
            { className: "btn-group" },
            h(
              "button",
              {
                type: "button",
                className: "btn btn-primary",
                disabled: busy || !txText.trim(),
                "data-testid": "tx-submit-btn",
                onClick: () =>
                  runAction(async () => {
                    const out = await postJson("/api/tx", {
                      text: txText,
                      mode: txMode,
                      loopback_only: txLoopback,
                    });
                    setFeedback({
                      kind: "ok",
                      text: `TX complete (${out.mode}, ${out.frames} frame(s), ~${out.estimated_sec}s)`,
                    });
                  }),
              },
              txLoopback ? "Send via Loopback" : "Transmit Audio"
            )
          )
        ),

        // Calibration Results + Classroom Scenarios + WAV Upload
        h(
          "article",
          { className: "panel" },
          h(
            "div",
            { className: "panel-head" },
            h("h2", { className: "panel-title" }, "Link Check & Offline Scenarios"),
            h("span", { className: "panel-sub" }, "Classroom Stimuli")
          ),
          h(
            "div",
            { className: "btn-group" },
            h(
              "button",
              {
                type: "button",
                className: "btn",
                disabled: busy,
                "data-testid": "demo-audible-btn",
                onClick: () => runAction(() => postJson("/api/demo", { sample: "audible_demo" })),
              },
              "Demo: Audible Frame"
            ),
            h(
              "button",
              {
                type: "button",
                className: "btn btn-amber",
                disabled: busy,
                "data-testid": "demo-fec-btn",
                onClick: () => runAction(() => postJson("/api/demo", { sample: "high_fec_demo" })),
              },
              "Demo: Ultrasonic + FEC Repair"
            ),
            h(
              "button",
              {
                type: "button",
                className: "btn btn-cyan",
                disabled: busy,
                "data-testid": "demo-attack-btn",
                onClick: () => runAction(() => postJson("/api/demo", { sample: "attack_sim" })),
              },
              "Demo: Rogue FSK Alert"
            ),
            h(
              "button",
              {
                type: "button",
                className: "btn",
                disabled: busy,
                onClick: () => wavInputRef.current && wavInputRef.current.click(),
              },
              "Analyze WAV..."
            ),
            h("input", {
              ref: wavInputRef,
              type: "file",
              accept: ".wav,audio/wav",
              className: "hidden-file-input",
              onChange: (e) => {
                const file = e.target.files && e.target.files[0];
                if (!file) return;
                runAction(async () => {
                  const fd = new FormData();
                  fd.append("file", file);
                  const res = await fetch("/api/wav/upload", { method: "POST", body: fd });
                  const data = await res.json().catch(() => ({}));
                  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
                  setFeedback({
                    kind: "ok",
                    text: `Analyzed ${file.name}: ${data.decoded} decoded, ${data.alerts} alert(s).`,
                  });
                });
                e.target.value = "";
              },
            })
          ),
          state.last_check
            ? h(
                "div",
                { className: "table-wrap", "data-testid": "check-result" },
                h(
                  "table",
                  { className: "data-table" },
                  h(
                    "thead",
                    null,
                    h(
                      "tr",
                      null,
                      h("th", null, "Band"),
                      h("th", null, "f0 SNR"),
                      h("th", null, "f1 SNR"),
                      h("th", null, "Tilt"),
                      h("th", null, "Verdict")
                    )
                  ),
                  h(
                    "tbody",
                    null,
                    (state.last_check.bands || []).map((row) =>
                      h(
                        "tr",
                        { key: row.band },
                        h("td", null, row.band.toUpperCase()),
                        h("td", { className: "tabular" }, `${row.f0_snr}x`),
                        h("td", { className: "tabular" }, `${row.f1_snr}x`),
                        h("td", { className: "tabular" }, row.tilt_db !== null ? `${row.tilt_db} dB` : "--"),
                        h("td", null, row.verdict)
                      )
                    )
                  )
                ),
                h("div", { className: "status-note" }, state.last_check.recommendation)
              )
            : h(
                "div",
                { className: "empty-state" },
                "Click 'Link Check' to grade audible vs. ultrasonic signal-to-noise ratio."
              )
        )
      ),

      // Message History & Monitor Alerts
      h(
        "section",
        { className: "grid-2" },
        h(
          "article",
          { className: "panel" },
          h(
            "div",
            { className: "panel-head" },
            h("h2", { className: "panel-title" }, `Message History (${(state.messages || []).length})`),
            h(
              "button",
              {
                type: "button",
                className: "btn",
                disabled: busy,
                "data-testid": "clear-history-btn",
                onClick: () => runAction(() => postJson("/api/history/clear", {})),
              },
              "Clear"
            )
          ),
          h(
            "div",
            { className: "log-list", "data-testid": "history-list" },
            (state.messages || []).length === 0
              ? h("div", { className: "empty-state" }, "No decoded frames yet.")
              : state.messages.map((m) =>
                  h(
                    "div",
                    { className: "log-item", key: m.id },
                    h(
                      "div",
                      { className: "log-item-head" },
                      h("span", null, `[${m.ts_hms}] ${m.direction} · ${String(m.mode).toUpperCase()} · ${m.bytes}B`),
                      h("span", { className: integrityPillClass(m.integrity) }, m.integrity)
                    ),
                    h("div", { className: "log-item-body" }, m.text),
                    h("div", { className: "log-item-head" }, h("span", null, m.badge))
                  )
                )
          )
        ),
        h(
          "article",
          { className: "panel" },
          h(
            "div",
            { className: "panel-head" },
            h("h2", { className: "panel-title" }, `IDS Monitor Alerts (${(state.alerts || []).length})`),
            h("span", { className: "panel-sub" }, `Threshold ${(state.confidence * 100).toFixed(0)}%`)
          ),
          h(
            "div",
            { className: "log-list", "data-testid": "alerts-list" },
            (state.alerts || []).length === 0
              ? h("div", { className: "empty-state" }, "No suspicious FSK modulation alerts raised.")
              : state.alerts.map((a) =>
                  h(
                    "div",
                    { className: "log-item", key: a.id },
                    h(
                      "div",
                      { className: "log-item-head" },
                      h(
                        "span",
                        null,
                        `[${a.ts_hms}] ${String(a.band).toUpperCase()} · ${Math.round(a.f0_hz)}/${Math.round(a.f1_hz)} Hz · ${a.est_baud} baud · SNR ${a.snr_db} dB`
                      ),
                      h(
                        "span",
                        { className: a.source === "generic_fsk" ? "pill pill-err" : "pill pill-warn" },
                        `${Math.round(a.confidence * 100)}% · ${a.source}`
                      )
                    ),
                    a.decoded_text
                      ? h("div", { className: "log-item-body" }, `Decoded: ${a.decoded_text}`)
                      : h("div", { className: "log-item-head" }, h("span", null, `${a.switches} shifts · ${a.est_bit_ms} ms/bit detected`))
                  )
                )
          )
        )
      )
    );
  }

  const root = ReactDOM.createRoot(document.getElementById("root"));
  root.render(h(App));
})();
