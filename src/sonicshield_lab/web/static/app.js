(function () {
  "use strict";

  const React = window.React;
  const ReactDOM = window.ReactDOM;
  const h = React.createElement;

  const MAX_WATERFALL_ROWS = 90;
  const MAX_HZ = 22500;
  const DEFAULT_BOUNDS = {
    min_hz: 500,
    max_hz: 22500,
    nyquist_limit_hz: 21600,
    min_sep_hz: 180,
    warn_rolloff_hz: 18000,
    audible_max_hz: 14000,
  };
  const PRESET_MARKER_COLORS = {
    audible: "#29d9f5",
    mid: "#ffb300",
    ultrasonic: "#00e676",
    high: "#00e676",
    custom: "#ff79c6",
  };
  const FALLBACK_MARKERS = [
    { hz: 1800, label: "1.8k", color: "#29d9f5" },
    { hz: 2600, label: "2.6k", color: "#29d9f5" },
    { hz: 7200, label: "7.2k", color: "#ffb300" },
    { hz: 8100, label: "8.1k", color: "#ffb300" },
    { hz: 16200, label: "16.2k", color: "#00e676" },
    { hz: 17200, label: "17.2k", color: "#00e676" },
  ];

  function formatFreqShort(hz) {
    if (!Number.isFinite(hz)) return "?";
    if (hz >= 1000) {
      const k = hz / 1000;
      return `${Number.isInteger(k) ? k : Number(k.toFixed(1))}k`;
    }
    return `${Math.round(hz)}`;
  }

  function validateCustomBandClient(f0Raw, f1Raw, bounds) {
    const b = bounds || DEFAULT_BOUNDS;
    const f0Str = String(f0Raw ?? "").trim();
    const f1Str = String(f1Raw ?? "").trim();
    if (!f0Str || !f1Str) {
      return { valid: false, error: "Enter both f0 and f1 in Hz.", warning: "", f0: null, f1: null };
    }
    const f0 = Number(f0Str);
    const f1 = Number(f1Str);
    if (!Number.isFinite(f0) || !Number.isFinite(f1)) {
      return { valid: false, error: "f0 and f1 must be finite numbers.", warning: "", f0: null, f1: null };
    }
    if (f0 <= 0 || f1 <= 0) {
      return { valid: false, error: "Frequencies must be positive.", warning: "", f0: null, f1: null };
    }
    if (f0 === f1) {
      return { valid: false, error: "f0 and f1 must be distinct.", warning: "", f0: null, f1: null };
    }
    if (f0 < b.min_hz || f1 < b.min_hz || f0 > b.max_hz || f1 > b.max_hz) {
      return {
        valid: false,
        error: `Tones must be within ${b.min_hz} - ${b.max_hz} Hz.`,
        warning: "",
        f0: null,
        f1: null,
      };
    }
    if (f0 >= b.nyquist_limit_hz || f1 >= b.nyquist_limit_hz) {
      return {
        valid: false,
        error: `Tones must be below ${b.nyquist_limit_hz} Hz (0.45 x sample rate).`,
        warning: "",
        f0: null,
        f1: null,
      };
    }
    const sep = Math.abs(f1 - f0);
    if (sep < b.min_sep_hz) {
      return {
        valid: false,
        error: `Tone separation (${Math.round(sep)} Hz) must be >= ${b.min_sep_hz} Hz for this profile.`,
        warning: "",
        f0: null,
        f1: null,
      };
    }
    const warnings = [];
    if (Math.max(f0, f1) > (b.warn_rolloff_hz || 18000)) {
      warnings.push("Above 18 kHz: many laptop microphones roll off strongly.");
    }
    if (Math.max(f0, f1) >= (b.audible_max_hz || 14000)) {
      warnings.push("Near-inaudible ultrasonic range selected; on-screen TX banner stays visible.");
    }
    return { valid: true, error: "", warning: warnings.join(" "), f0, f1 };
  }

  function buildCanvasMarkers(state, preview) {
    const markers = [];
    const list = state && Array.isArray(state.active_markers) && state.active_markers.length > 0
      ? state.active_markers
      : null;
    if (list) {
      for (const item of list) {
        const key = String(item.name || "custom").toLowerCase();
        const color = PRESET_MARKER_COLORS[key] || "#ff79c6";
        markers.push({ hz: item.f0_hz, label: formatFreqShort(item.f0_hz), color });
        markers.push({ hz: item.f1_hz, label: formatFreqShort(item.f1_hz), color });
      }
    } else {
      markers.push(...FALLBACK_MARKERS);
    }
    if (preview && Number.isFinite(preview.f0) && Number.isFinite(preview.f1)) {
      const samePair =
        list &&
        list.some(
          (item) => Math.abs(item.f0_hz - preview.f0) < 1 && Math.abs(item.f1_hz - preview.f1) < 1
        );
      if (!samePair) {
        markers.push({ hz: preview.f0, label: `${formatFreqShort(preview.f0)}*`, color: "#ff79c6" });
        markers.push({ hz: preview.f1, label: `${formatFreqShort(preview.f1)}*`, color: "#ff79c6" });
      }
    }
    return markers;
  }

  function describeBandTones(state) {
    if (!state) return "";
    const markers = Array.isArray(state.active_markers) ? state.active_markers : [];
    if (state.band === "auto" || markers.length > 1) {
      return markers.map((m) => `${String(m.name).toUpperCase()} ${Math.round(m.f0_hz)}/${Math.round(m.f1_hz)}`).join(" · ");
    }
    if (markers.length === 1) {
      const m = markers[0];
      return `${Math.round(m.f0_hz)}/${Math.round(m.f1_hz)} Hz`;
    }
    return "";
  }

  function resolveSelectedBandPair(bandKey, customF0, customF1, presets) {
    if (bandKey === "custom") {
      return { f0: Number(customF0), f1: Number(customF1) };
    }
    const p = presets && presets[bandKey];
    if (p) return { f0: p.f0_hz, f1: p.f1_hz };
    if (bandKey === "mid") return { f0: 7200, f1: 8100 };
    if (bandKey === "ultrasonic" || bandKey === "high") return { f0: 16200, f1: 17200 };
    return { f0: 1800, f1: 2600 };
  }

  function extractErrorDetail(data, status) {
    if (!data || data.detail == null) return `HTTP ${status}`;
    if (typeof data.detail === "string") return data.detail;
    if (Array.isArray(data.detail)) {
      return data.detail
        .map((item) => (item && item.msg ? String(item.msg).replace(/^Value error,\s*/i, "") : JSON.stringify(item)))
        .join("; ");
    }
    return String(data.detail);
  }

  async function postJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(extractErrorDetail(data, res.status));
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

  function drawSpectrum(canvas, bins, markers) {
    if (!canvas) return;
    const data = bins && bins.length > 0 ? bins : Array(64).fill(-95);
    const activeMarkers = Array.isArray(markers) && markers.length > 0 ? markers : FALLBACK_MARKERS;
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

    const barW = w / data.length;
    for (let i = 0; i < data.length; i += 1) {
      const norm = Math.max(0.02, Math.min(1, (data[i] + 95) / 95));
      const bh = Math.round(norm * (height - 20));
      const x = i * barW;
      const y = height - 16 - bh;
      ctx.fillStyle = norm > 0.72 ? "#ffb300" : norm > 0.42 ? "#00e676" : "#1f7a53";
      ctx.fillRect(x + 1, y, Math.max(1, barW - 2), bh);
    }

    // Active carrier frequency markers
    ctx.font = "11px monospace";
    activeMarkers.forEach((m, idx) => {
      const mx = Math.round((m.hz / MAX_HZ) * w) + 0.5;
      ctx.strokeStyle = m.color || "#29d9f5";
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(mx, 0);
      ctx.lineTo(mx, height - 16);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = m.color || "#29d9f5";
      const labelY = idx % 2 === 0 ? 12 : 25;
      ctx.fillText(m.label, Math.min(w - 48, mx + 4), labelY);
    });

    ctx.fillStyle = "#7e9a8d";
    ctx.fillText("0 kHz", 4, height - 4);
    ctx.fillText("11 kHz", Math.round(w * 0.48), height - 4);
    ctx.fillText("22.5 kHz", w - 58, height - 4);
  }

  function drawWaterfall(canvas, historyRows, markers) {
    if (!canvas) return;
    const activeMarkers = Array.isArray(markers) && markers.length > 0 ? markers : FALLBACK_MARKERS;
    const ctx = canvas.getContext("2d");
    const w = canvas.width;
    const height = canvas.height;
    ctx.fillStyle = "#040706";
    ctx.fillRect(0, 0, w, height);

    if (historyRows && historyRows.length > 0) {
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
    }

    ctx.lineWidth = 1;
    for (const m of activeMarkers) {
      ctx.strokeStyle = m.color || "rgba(41, 217, 245, 0.45)";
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
    const [txBand, setTxBand] = React.useState("audible");
    const [txCustomF0, setTxCustomF0] = React.useState("4200");
    const [txCustomF1, setTxCustomF1] = React.useState("5100");
    const [txLoopback, setTxLoopback] = React.useState(true);
    const [txInFlightBanner, setTxInFlightBanner] = React.useState("");

    const [rxBandChoice, setRxBandChoice] = React.useState("auto");
    const [rxCustomF0, setRxCustomF0] = React.useState("4200");
    const [rxCustomF1, setRxCustomF1] = React.useState("5100");
    const lastServerBandKeyRef = React.useRef("");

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
            band: msg.band,
            mode: msg.mode,
            f0_hz: msg.f0_hz,
            f1_hz: msg.f1_hz,
            active_markers: msg.active_markers || prev.active_markers,
            tx_active: msg.tx_active,
            tx_banner: msg.tx_banner,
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

    React.useEffect(() => {
      if (!state) return;
      const serverBand = state.band || (state.mode === "high" ? "ultrasonic" : state.mode) || "auto";
      const key = `${serverBand}|${state.f0_hz ?? ""}|${state.f1_hz ?? ""}`;
      if (key !== lastServerBandKeyRef.current) {
        lastServerBandKeyRef.current = key;
        setRxBandChoice(serverBand);
        if (serverBand === "custom" && state.f0_hz != null && state.f1_hz != null) {
          setRxCustomF0(String(Math.round(state.f0_hz)));
          setRxCustomF1(String(Math.round(state.f1_hz)));
        }
      }
    }, [state]);

    const bounds = (state && state.band_bounds) || DEFAULT_BOUNDS;
    const rxCustomCheck = validateCustomBandClient(rxCustomF0, rxCustomF1, bounds);
    const txCustomCheck = validateCustomBandClient(txCustomF0, txCustomF1, bounds);

    const previewCustom =
      txBand === "custom" && txCustomCheck.valid
        ? { f0: txCustomCheck.f0, f1: txCustomCheck.f1 }
        : rxBandChoice === "custom" && rxCustomCheck.valid
        ? { f0: rxCustomCheck.f0, f1: rxCustomCheck.f1 }
        : null;

    React.useEffect(() => {
      if (!state) return;
      const markers = buildCanvasMarkers(state, previewCustom);
      drawSpectrum(spectrumCanvasRef.current, state.spectrum_db, markers);
      drawWaterfall(waterfallCanvasRef.current, waterfallRowsRef.current, markers);
    }, [
      state,
      rxBandChoice,
      rxCustomF0,
      rxCustomF1,
      txBand,
      txCustomF0,
      txCustomF1,
      previewCustom ? previewCustom.f0 : null,
      previewCustom ? previewCustom.f1 : null,
    ]);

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
    const activeTonesLabel = describeBandTones(state);
    const effectiveBandTitle = state.active_mode
      ? String(state.active_mode).toUpperCase()
      : `${String(state.band || state.mode).toUpperCase()}${activeTonesLabel ? ` (${activeTonesLabel})` : ""}`;
    const effectiveTxBanner = (state.tx_active && state.tx_banner) || txInFlightBanner;
    const ultrasonicSelected =
      txBand === "ultrasonic" ||
      rxBandChoice === "ultrasonic" ||
      state.band === "ultrasonic" ||
      (txBand === "custom" && txCustomCheck.valid && Math.max(txCustomCheck.f0, txCustomCheck.f1) >= (bounds.audible_max_hz || 14000)) ||
      (state.f0_hz != null && state.f1_hz != null && Math.max(state.f0_hz, state.f1_hz) >= (bounds.audible_max_hz || 14000));
    const markerLegend = buildCanvasMarkers(state, previewCustom)
      .map((m) => m.label)
      .join(" / ");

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

      effectiveTxBanner
        ? h(
            "div",
            {
              className: "tx-active-banner",
              role: "status",
              "aria-live": "assertive",
              "data-testid": "tx-active-banner",
            },
            h("span", null, effectiveTxBanner),
            h("span", { className: "pill pill-cyan" }, "USER-TRIGGERED TX")
          )
        : null,

      ultrasonicSelected
        ? h(
            "div",
            {
              className: "ultrasonic-notice",
              role: "note",
              "data-testid": "ultrasonic-notice",
            },
            "Near-inaudible ultrasonic tones active/selected (~16.2/17.2 kHz or >=14 kHz): keep visible disclosure active; laptop mics often roll off above 18 kHz."
          )
        : null,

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
            h("span", { "data-testid": "band-meta" }, `Band: ${effectiveBandTitle}`),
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
            h("span", { className: "panel-sub", "data-testid": "marker-legend" }, `Markers: ${markerLegend}`)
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
                  value: rxBandChoice,
                  disabled: busy,
                  "data-testid": "mode-select",
                  onChange: (e) => {
                    const next = e.target.value;
                    setRxBandChoice(next);
                    if (next !== "custom") {
                      runAction(() => postJson("/api/profile", { band: next }));
                    }
                  },
                },
                h("option", { value: "auto" }, "Auto (Audible + Mid + Ultrasonic)"),
                h("option", { value: "audible" }, "Audible (1800 / 2600 Hz)"),
                h("option", { value: "mid" }, "Mid (7200 / 8100 Hz)"),
                h("option", { value: "ultrasonic" }, "Ultrasonic / Near-Silent (16200 / 17200 Hz)"),
                h("option", { value: "custom" }, "Custom (f0 / f1 Hz)")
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
                h("option", { value: "mid" }, "Mid Only"),
                h("option", { value: "ultrasonic" }, "Ultrasonic Only")
              )
            )
          ),
          rxBandChoice === "custom"
            ? h(
                "div",
                null,
                h(
                  "div",
                  { className: "custom-band-row" },
                  h(
                    "label",
                    { className: "field-label" },
                    "RX f0 (Hz)",
                    h("input", {
                      type: "number",
                      className: "input",
                      value: rxCustomF0,
                      min: bounds.min_hz,
                      max: bounds.max_hz,
                      step: "10",
                      "data-testid": "rx-custom-f0",
                      onChange: (e) => setRxCustomF0(e.target.value),
                    })
                  ),
                  h(
                    "label",
                    { className: "field-label" },
                    "RX f1 (Hz)",
                    h("input", {
                      type: "number",
                      className: "input",
                      value: rxCustomF1,
                      min: bounds.min_hz,
                      max: bounds.max_hz,
                      step: "10",
                      "data-testid": "rx-custom-f1",
                      onChange: (e) => setRxCustomF1(e.target.value),
                    })
                  ),
                  h(
                    "button",
                    {
                      type: "button",
                      className: "btn btn-cyan",
                      disabled: busy || !rxCustomCheck.valid,
                      "data-testid": "rx-band-apply",
                      onClick: () =>
                        runAction(() =>
                          postJson("/api/profile", {
                            band: "custom",
                            f0: rxCustomCheck.f0,
                            f1: rxCustomCheck.f1,
                          })
                        ),
                    },
                    "Apply Custom"
                  )
                ),
                !rxCustomCheck.valid
                  ? h(
                      "div",
                      { className: "inline-validation err", role: "alert", "data-testid": "rx-band-error" },
                      rxCustomCheck.error
                    )
                  : rxCustomCheck.warning
                  ? h(
                      "div",
                      { className: "inline-validation warn", "data-testid": "rx-band-warn" },
                      rxCustomCheck.warning
                    )
                  : null
              )
            : null,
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
                onClick: () => {
                  const payload =
                    state.band === "custom" && state.f0_hz != null && state.f1_hz != null
                      ? {
                          band: "custom",
                          f0: state.f0_hz,
                          f1: state.f1_hz,
                          loopback: !state.capture_running,
                        }
                      : {
                          band: state.band || "auto",
                          loopback: !state.capture_running,
                        };
                  runAction(() => postJson("/api/check", payload));
                },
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
                  value: txBand,
                  disabled: busy,
                  "data-testid": "tx-band-select",
                  onChange: (e) => setTxBand(e.target.value),
                },
                h("option", { value: "audible" }, "Audible (1800 / 2600 Hz)"),
                h("option", { value: "mid" }, "Mid (7200 / 8100 Hz)"),
                h("option", { value: "ultrasonic" }, "Ultrasonic / Near-Silent (16200 / 17200 Hz)"),
                h("option", { value: "custom" }, "Custom (f0 / f1 Hz)")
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
          txBand === "custom"
            ? h(
                "div",
                null,
                h(
                  "div",
                  { className: "form-row" },
                  h(
                    "label",
                    { className: "field-label" },
                    "TX f0 (Hz)",
                    h("input", {
                      type: "number",
                      className: "input",
                      value: txCustomF0,
                      min: bounds.min_hz,
                      max: bounds.max_hz,
                      step: "10",
                      "data-testid": "tx-custom-f0",
                      onChange: (e) => setTxCustomF0(e.target.value),
                    })
                  ),
                  h(
                    "label",
                    { className: "field-label" },
                    "TX f1 (Hz)",
                    h("input", {
                      type: "number",
                      className: "input",
                      value: txCustomF1,
                      min: bounds.min_hz,
                      max: bounds.max_hz,
                      step: "10",
                      "data-testid": "tx-custom-f1",
                      onChange: (e) => setTxCustomF1(e.target.value),
                    })
                  )
                ),
                !txCustomCheck.valid
                  ? h(
                      "div",
                      { className: "inline-validation err", role: "alert", "data-testid": "tx-band-error" },
                      txCustomCheck.error
                    )
                  : txCustomCheck.warning
                  ? h(
                      "div",
                      { className: "inline-validation warn", "data-testid": "tx-band-warn" },
                      txCustomCheck.warning
                    )
                  : null
              )
            : null,
          h(
            "div",
            { className: "btn-group" },
            h(
              "button",
              {
                type: "button",
                className: "btn btn-primary",
                disabled: busy || !txText.trim() || (txBand === "custom" && !txCustomCheck.valid),
                "data-testid": "tx-submit-btn",
                onClick: () =>
                  runAction(async () => {
                    const pair = resolveSelectedBandPair(txBand, txCustomCheck.f0, txCustomCheck.f1, state.band_presets);
                    const banner = `TX ACTIVE (${txBand}, ${Math.round(pair.f0)} / ${Math.round(pair.f1)} Hz) — ${txLoopback ? "LOOPBACK" : "SPEAKER"}`;
                    setTxInFlightBanner(banner);
                    try {
                      const body =
                        txBand === "custom"
                          ? {
                              text: txText,
                              band: "custom",
                              f0: txCustomCheck.f0,
                              f1: txCustomCheck.f1,
                              loopback_only: txLoopback,
                            }
                          : {
                              text: txText,
                              band: txBand,
                              loopback_only: txLoopback,
                            };
                      const out = await postJson("/api/tx", body);
                      setFeedback({
                        kind: "ok",
                        text: `TX complete (${out.band || out.mode} ${Math.round(out.f0_hz || pair.f0)}/${Math.round(out.f1_hz || pair.f1)} Hz, ${out.frames} frame(s), ~${out.estimated_sec}s)`,
                      });
                    } finally {
                      setTxInFlightBanner("");
                    }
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
