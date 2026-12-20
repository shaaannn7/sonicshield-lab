#!/usr/bin/env python3
"""Build the 10-slide SonicShield Lab customer deck (`docs/startup/SonicShield_Lab_Deck.pptx`).

Design approach:
- Projector-first high-contrast SIGINT palette matching the terminal & web dashboard:
  deep obsidian canvas (#07100C), crisp bordered slate panel (#0E1914), phosphor green
  accent (#00E676), cyan data highlight (#29D9F5), amber warning (#FFB300), and
  crisp mint-white body copy (#EAF4EE).
- Web-safe fonts only (Arial + Courier New), tabular numbers, 16:9 widescreen,
  sharp modular grid cards + native table + embedded evaluation chart.
"""

from __future__ import annotations

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

C_BG = RGBColor(7, 16, 12)
C_PANEL = RGBColor(14, 25, 20)
C_HEADER_ROW = RGBColor(20, 38, 30)
C_BORDER = RGBColor(38, 68, 54)
C_GREEN = RGBColor(0, 230, 118)
C_CYAN = RGBColor(41, 217, 245)
C_AMBER = RGBColor(255, 179, 0)
C_RED = RGBColor(255, 69, 58)
C_TEXT = RGBColor(234, 244, 238)
C_MUTED = RGBColor(147, 173, 160)


def _new_slide(prs: Presentation, kicker: str, title: str, slide_num: int):  # type: ignore[no-untyped-def]
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(7.5))
    bg.fill.solid()
    bg.fill.fore_color.rgb = C_BG
    bg.line.fill.background()

    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.45), Inches(0.38), Inches(0.08), Inches(0.68))
    bar.fill.solid()
    bar.fill.fore_color.rgb = C_GREEN
    bar.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.65), Inches(0.32), Inches(12.0), Inches(0.85))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    p0 = tf.paragraphs[0]
    r0 = p0.add_run()
    r0.text = kicker.upper()
    r0.font.name = "Courier New"
    r0.font.size = Pt(11)
    r0.font.bold = True
    r0.font.color.rgb = C_CYAN

    p1 = tf.add_paragraph()
    r1 = p1.add_run()
    r1.text = title
    r1.font.name = "Arial"
    r1.font.size = Pt(25)
    r1.font.bold = True
    r1.font.color.rgb = C_TEXT

    rule = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.45), Inches(1.22), Inches(12.433), Inches(0.02))
    rule.fill.solid()
    rule.fill.fore_color.rgb = C_BORDER
    rule.line.fill.background()

    ft = slide.shapes.add_textbox(Inches(0.45), Inches(7.12), Inches(12.4), Inches(0.3))
    ftf = ft.text_frame
    fp = ftf.paragraphs[0]
    fp.alignment = PP_ALIGN.RIGHT
    fr = fp.add_run()
    fr.text = f"SonicShield Lab v0.2.0  |  Educational & Defensive Air-Gap Kit  |  {slide_num} / 10"
    fr.font.name = "Courier New"
    fr.font.size = Pt(10)
    fr.font.color.rgb = C_MUTED
    return slide


def _add_card(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    heading: str,
    bullets: list[str],
    *,
    accent: RGBColor = C_GREEN,
    mono_body: bool = False,
) -> None:
    box = slide.shapes.add_shape(
        MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(width), Inches(height)
    )
    box.fill.solid()
    box.fill.fore_color.rgb = C_PANEL
    box.line.color.rgb = C_BORDER
    box.line.width = Pt(1.25)

    strip = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(width), Inches(0.06))
    strip.fill.solid()
    strip.fill.fore_color.rgb = accent
    strip.line.fill.background()

    tb = slide.shapes.add_textbox(
        Inches(left + 0.22), Inches(top + 0.16), Inches(width - 0.44), Inches(height - 0.28)
    )
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0

    hp = tf.paragraphs[0]
    hr = hp.add_run()
    hr.text = heading
    hr.font.name = "Arial"
    hr.font.size = Pt(16)
    hr.font.bold = True
    hr.font.color.rgb = accent

    for line in bullets:
        bp = tf.add_paragraph()
        bp.space_before = Pt(6)
        br = bp.add_run()
        br.text = f"•  {line}" if not line.startswith((" ", "-", "1.", "2.", "3.", "4.")) else line
        br.font.name = "Courier New" if mono_body else "Arial"
        br.font.size = Pt(12 if mono_body else 13.5)
        br.font.color.rgb = C_TEXT


def _style_table_cell(cell, text: str, *, header: bool = False, color: RGBColor = C_TEXT, align: PP_ALIGN = PP_ALIGN.LEFT) -> None:  # type: ignore[no-untyped-def]
    cell.fill.solid()
    cell.fill.fore_color.rgb = C_HEADER_ROW if header else C_PANEL
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf = cell.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.1)
    tf.margin_right = Inches(0.08)
    tf.margin_top = Inches(0.05)
    tf.margin_bottom = Inches(0.05)
    p = tf.paragraphs[0]
    p.alignment = align
    r = p.add_run()
    r.text = text
    r.font.name = "Courier New"
    r.font.size = Pt(12 if header else 12.5)
    r.font.bold = header
    r.font.color.rgb = C_CYAN if header else color


def build_deck(root: Path) -> Path:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Slide 1 — Hero Cover
    s1 = prs.slides.add_slide(prs.slide_layouts[6])
    bg1 = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(7.5))
    bg1.fill.solid()
    bg1.fill.fore_color.rgb = C_BG
    bg1.line.fill.background()

    accent_l = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.75), Inches(1.35), Inches(0.14), Inches(4.55))
    accent_l.fill.solid()
    accent_l.fill.fore_color.rgb = C_GREEN
    accent_l.line.fill.background()

    tb1 = s1.shapes.add_textbox(Inches(1.15), Inches(1.35), Inches(11.3), Inches(4.8))
    tf1 = tb1.text_frame
    tf1.word_wrap = True
    p = tf1.paragraphs[0]
    r = p.add_run()
    r.text = "ACOUSTIC SIGNALING  ·  ERROR CORRECTION  ·  DEFENSIVE MONITORING"
    r.font.name = "Courier New"
    r.font.size = Pt(14)
    r.font.bold = True
    r.font.color.rgb = C_CYAN

    p2 = tf1.add_paragraph()
    p2.space_before = Pt(18)
    r2 = p2.add_run()
    r2.text = "SonicShield Lab"
    r2.font.name = "Arial"
    r2.font.size = Pt(54)
    r2.font.bold = True
    r2.font.color.rgb = C_TEXT

    p3 = tf1.add_paragraph()
    p3.space_before = Pt(14)
    r3 = p3.add_run()
    r3.text = (
        "A safe, hands-on lab that shows how sound can carry data across an air gap,\n"
        "and how to detect and defend against it."
    )
    r3.font.name = "Arial"
    r3.font.size = Pt(22)
    r3.font.color.rgb = C_MUTED

    p4 = tf1.add_paragraph()
    p4.space_before = Pt(32)
    r4 = p4.add_run()
    r4.text = "v0.2.0  |  100% Offline Execution  |  Zero Cloud / Telemetry  |  Schools · Red/Blue Teams · Universities"
    r4.font.name = "Courier New"
    r4.font.size = Pt(13)
    r4.font.color.rgb = C_GREEN

    # Slide 2 — The Gap
    s2 = _new_slide(prs, "01 · Problem Statement", "Why Slides Fail to Teach Physical Side-Channels", 2)
    _add_card(
        s2, 0.55, 1.5, 5.95, 2.55,
        "School & University Gap",
        [
            "Students memorize Wi-Fi/link rules without seeing how digital bits map to physical waves.",
            "Slides cannot match hearing a beep or watching a 17 kHz chirp decode live on a projector.",
            "Teachers lack offline-safe 45-minute turn-key kits with worksheets and zero firewall hurdles.",
        ],
        accent=C_CYAN,
    )
    _add_card(
        s2, 6.83, 1.5, 5.95, 2.55,
        "Security Team & Compliance Gap",
        [
            "Awareness suites (KnowBe4, TryHackMe, NINJIO) focus on phishing & cloud VMs, not hardware audio channels.",
            "Teams cannot hand risky offensive malware samples to students or general staff.",
            "Defenders need transparent, auditable out-of-band acoustic FSK anomaly detectors.",
        ],
        accent=C_AMBER,
    )
    _add_card(
        s2, 0.55, 4.35, 12.23, 2.4,
        "The SonicShield Principle: Safe-by-Design Transparency",
        [
            "Every transmit action is explicit and visible (never stealth, persistent, or network-exfiltrating).",
            "Runs across Windows, macOS, and Linux in air-gapped rooms with zero internet, CDNs, or telemetry.",
            "Every demonstration concludes with physical mitigations: SCIF shielding, mic rules, and anomaly monitoring.",
        ],
        accent=C_GREEN,
    )

    # Slide 3 — Three Core Customer Segments
    s3 = _new_slide(prs, "02 · Audiences", "Built for Three Complementary Customers", 3)
    _add_card(
        s3, 0.55, 1.55, 3.85, 5.1,
        "1. Schools & Cyber Trainers",
        [
            "Target: Grades 6–10 (ages 11–16) & school safety assemblies.",
            "Mode A (1.8 / 2.6 kHz) audible tones teach binary & ASCII visually.",
            "Mode B (16.2 / 17.2 kHz) creates the 'only students hear it!' age-split moment.",
            "Includes 45-min lesson plan, printable quiz, answer key, and parent info sheet.",
        ],
        accent=C_GREEN,
    )
    _add_card(
        s3, 4.74, 1.55, 3.85, 5.1,
        "2. Red / Blue Security Teams",
        [
            "Proves why 'Airplane Mode' does not eliminate mechanical acoustic leaks.",
            "v3 HMAC-SHA256 + uint32 counter shows AUTHENTIC vs UNVERIFIED vs REPLAY.",
            "airgap monitor emits JSONL logs and loopback webhooks for tabletop SOC drills.",
            "STRIDE threat model and Semgrep/AST invariants inspectable by internal AppSec.",
        ],
        accent=C_CYAN,
    )
    _add_card(
        s3, 8.93, 1.55, 3.85, 5.1,
        "3. University DSP & InfoSec Labs",
        [
            "Hands-on study of Hann Goertzel SNR scoring and 10x oversampled tracking.",
            "Byte-exact worked wire vectors across v1, v2, v2-MF, and v3 in PROTOCOL.md.",
            "Seeded airgap sweep stress benchmarks across reverb, chatter, and dropouts.",
            "Clean typed Python SDK (NumPy core) ready for engineering coursework.",
        ],
        accent=C_AMBER,
    )

    # Slide 4 — Physics & Protocol Architecture
    s4 = _new_slide(prs, "03 · Engineering Architecture", "Versioned Acoustic Protocol & Offline Stack", 4)
    _add_card(
        s4, 0.55, 1.5, 6.0, 2.55,
        "Dual-Band Continuous-Phase FSK",
        [
            "Audible Band: f0=1800 Hz, f1=2600 Hz (crowded/echoey halls)",
            "Near-Silent Band: f0=16200 Hz, f1=17200 Hz (48 kHz passband)",
            "10x oversampled Goertzel + quadratic peak drift tracking",
            "Pre-sync 0xAA 0xAA pattern + 4 orthogonal SFD delimiters",
        ],
        accent=C_CYAN,
        mono_body=True,
    )
    _add_card(
        s4, 6.78, 1.5, 6.0, 2.55,
        "Progressive Frame Integrity (v1 -> v3)",
        [
            "v1 (SFD 0xD5): Legacy CRC-8 plain framing (preserved forever)",
            "v2 (SFD 0x2A): RS(3,1) hdr + GF(256) RS(~25%) + CRC-16",
            "v2-MF (SFD 0xB3): Bounded chunk reassembly for long text",
            "v3 (SFD 0x4C): Truncated HMAC-SHA256 + u32 replay guard",
        ],
        accent=C_GREEN,
        mono_body=True,
    )
    _add_card(
        s4, 0.55, 4.3, 12.23, 2.45,
        "Modular Cross-Platform Packaging (sonicshield-lab)",
        [
            "Core Runtime (NumPy only, Python 3.10–3.14): Codec math, Linux CLI backends (pw-play/paplay/aplay), terminal HUDs.",
            "Optional [audio] Extra: sounddevice (PortAudio) automatic backend for Windows and macOS.",
            "Optional [web] Extra: FastAPI + Uvicorn + bundled local React 18 UI (zero external CDNs or network calls).",
            "Deployment: pip wheel/sdist, single-file offline .pyz zipapp, plus airgap doctor redacted support bundles.",
        ],
        accent=C_MUTED,
    )

    # Slide 5 — Reliability Benchmarks (Native PowerPoint Table + Cards)
    s5 = _new_slide(prs, "04 · Verified Reliability", "Hard-Channel Benchmark: Reed-Solomon + Bit-Time Scaling", 5)
    tbl_shape = s5.shapes.add_table(4, 6, Inches(0.55), Inches(1.55), Inches(7.35), Inches(2.35))
    tbl = tbl_shape.table
    col_widths = [1.15, 1.15, 1.15, 1.25, 1.25, 1.4]
    for ci, cw in enumerate(col_widths):
        tbl.columns[ci].width = Inches(cw)
    headers = ["Profile", "Rate", "40B Time", "High Band", "Audible", "false_ok"]
    for ci, h_txt in enumerate(headers):
        _style_table_cell(tbl.cell(0, ci), h_txt, header=True, align=PP_ALIGN.RIGHT if ci >= 1 else PP_ALIGN.LEFT)
    rows_data = [
        ("fast", "33.3 bps", "11.32 s", "54.7%", "41.8%", "1 (-15dB)"),
        ("standard", "20.0 bps", "24.12 s", "77.6%", "74.7%", "0 (PASS)"),
        ("robust", "10.0 bps", "47.72 s", "88.8%", "88.8%", "0 (PASS)"),
    ]
    for ri, rdata in enumerate(rows_data, start=1):
        row_col = C_AMBER if ri == 1 else C_GREEN
        for ci, val in enumerate(rdata):
            _style_table_cell(
                tbl.cell(ri, ci),
                val,
                color=row_col if ci in (0, 5) else C_TEXT,
                align=PP_ALIGN.RIGHT if ci >= 1 else PP_ALIGN.LEFT,
            )

    _add_card(
        s5, 0.55, 4.15, 7.35, 2.6,
        "Seed 2026 Stress Findings (17 Harsh Simulated Scenarios / Band)",
        [
            "150 ms mid-frame dropout: fast falls to 0–10% while standard and robust reach 100%.",
            "Hall reverb RT60 0.8s (+6 dB): fast fails (0%), standard hits 10/30%, robust reaches 60/90%.",
            "CI benchmark workflow enforces threshold floors in benchmarks/thresholds.json.",
        ],
        accent=C_CYAN,
    )
    _add_card(
        s5, 8.15, 1.55, 4.63, 2.45,
        "Live Classroom Teaching Moment",
        [
            "Students clap during transmission; RS parity heals corrupted bytes automatically.",
            "HUD turns amber (FEC REPAIRED N BYTES) proving math fixed noisy sound waves.",
        ],
        accent=C_AMBER,
    )
    _add_card(
        s5, 8.15, 4.2, 4.63, 2.55,
        "Verification Boundary (Honest Claim)",
        [
            "Figures measure deterministic simulated room noise, reverb, AGC pumping, & dropouts.",
            "Real speakers and rooms must be checked locally via airgap check + --calibrate.",
        ],
        accent=C_RED,
    )

    # Slide 6 — Defensive Detection Mode (`airgap monitor`) + Real Chart Image
    s6 = _new_slide(prs, "05 · Defensive Security", "Unknown-FSK Out-of-Band Anomaly Detection (airgap monitor)", 6)
    chart_path = Path(__file__).resolve().parent.parent / "docs" / "assets" / "monitor_eval_summary.png"
    if chart_path.exists():
        s6.shapes.add_picture(str(chart_path), Inches(0.55), Inches(1.55), width=Inches(7.35))
    _add_card(
        s6, 8.15, 1.55, 4.65, 5.15,
        "Protocol-Agnostic IDS Architecture",
        [
            "Simultaneously scans audible (0.8–4.5k), mid (4.5–14k), and ultrasonic (14–22.5k).",
            "Alerts on sustained narrowband frequency toggling even when framing is unknown.",
            "57-clip synthetic evaluation: 80.0% TPR (20/25), 6.2% FPR (2/32), 90.9% precision.",
            "Suppresses speech, music, alarms, AC fans & PCM floor bias (-66 dBFS threshold).",
            "Outputs terminal HUD, JSONL audit trail, and loopback-restricted local webhooks.",
        ],
        accent=C_CYAN,
    )

    # Slide 7 — Projector Terminal HUD & Local Web Dashboard
    s7 = _new_slide(prs, "06 · User Experience", "Projector-Ready Terminal HUD & Local Web Workbench", 7)
    _add_card(
        s7, 0.55, 1.55, 5.95, 5.15,
        "Terminal Stage Tools (tx, rx, monitor)",
        [
            "Flicker-free alternate-screen rendering tested at 80x24, 100x30, and 120x40 sizes.",
            "Width-aware emoji/CJK wrapping and strict ANSI escape sanitization.",
            "Projector banners (LISTENING / SYNC LOCKED / VERIFIED / ERROR) + 6-second hold.",
            "airgap check grades per-band SNR and spectral tilt in one clear table.",
        ],
        accent=C_GREEN,
    )
    _add_card(
        s7, 6.83, 1.55, 5.95, 5.15,
        "Optional Local Web UI (airgap web, 127.0.0.1)",
        [
            "FastAPI + WebSocket real-time 0–22.5 kHz spectrum and scrolling waterfall canvas.",
            "Bundled React 18 UMD assets inside package (0 external requests, CSP script-src self).",
            "One-click offline demos: speakerless Loopback TX, FEC repair, and Rogue FSK alert sim.",
            "Headless Chromium E2E test verifies canvas pixels, responsive layouts, & zero console errors.",
        ],
        accent=C_CYAN,
    )

    # Slide 8 — Pricing & Licensing Models
    s8 = _new_slide(prs, "07 · Go-To-Market", "Three Commercial Packaging Options (With Open Core)", 8)
    _add_card(
        s8, 0.55, 1.55, 3.85, 5.15,
        "Option 1: Open Core + Paid Kits",
        [
            "Core CLI & Codec: $0 (Apache-2.0 open source).",
            "Classroom Pro Kit: $149 / school / yr* (USB bundles, printable packets, HCL presets).",
            "Enterprise Awareness Pack: $950 / team / yr* (commercial license, SIEM hooks, branding).",
            "*Recommended pilot launch.",
        ],
        accent=C_GREEN,
    )
    _add_card(
        s8, 4.74, 1.55, 3.85, 5.15,
        "Option 2: Per-Seat Training",
        [
            "$19 / workshop seat* or $39 / pro trainee / yr*.",
            "Volume tier at $12/seat* (250+ users) with zero cloud license phone-home.",
            "Fits commercial cyber bootcamps, CTF workshops, and corporate training days.",
        ],
        accent=C_CYAN,
    )
    _add_card(
        s8, 8.93, 1.55, 3.85, 5.15,
        "Option 3: Support & SLA",
        [
            "$2,400–$6,000 / org / yr* for defense teams and university departments.",
            "Signed reproducible releases, CycloneDX SBOM attestations, custom frequency tuning.",
            "*All revenue figures are commercial assumptions pending field pilots.",
        ],
        accent=C_AMBER,
    )

    # Slide 9 — 90-Day Roadmap
    s9 = _new_slide(prs, "08 · Execution Plan", "90-Day Validation, Hardware HCL & Release Roadmap", 9)
    _add_card(
        s9, 0.55, 1.55, 3.85, 5.15,
        "Days 1–30: Field Pilots & HCL",
        [
            "Publish signed v0.2.0 wheels & offline .pyz bundle with CI pip-audit gate.",
            "Measure real speaker/mic pairs across 10 common school laptops at 1m, 3m, and 6m.",
            "Run 5 pilot workshops (ages 11–16) validating < 5-minute teacher setup.",
        ],
        accent=C_GREEN,
    )
    _add_card(
        s9, 4.74, 1.55, 3.85, 5.15,
        "Days 31–60: Platform & Ops",
        [
            "Signed macOS .pkg and Windows .msi installers for zero-Python IT admins.",
            "One-click PNG spectrogram snapshot export from airgap web for lab reports.",
            "SIEM syslog and CEF field-mapping presets for airgap monitor alerts.",
        ],
        accent=C_CYAN,
    )
    _add_card(
        s9, 8.93, 1.55, 3.85, 5.15,
        "Days 61–90: Commercial v1.0",
        [
            "Launch Classroom Pro & Enterprise Packs shaped by pilot feedback.",
            "Explore partner bundles with awareness vendors and educator networks.",
            "Tag v1.0.0 release following multi-room physical hardware verification.",
        ],
        accent=C_AMBER,
    )

    # Slide 10 — Verified Evidence vs Assumptions & CTA
    s10 = _new_slide(prs, "09 · Verification Ledger", "What Is Proven Today vs. What We Validate Next", 10)
    _add_card(
        s10, 0.55, 1.55, 5.95, 5.15,
        "Verified in Repository (v0.2.0 Evidence)",
        [
            "Protocol codecs (v1, v2, v2-MF, v3), Hypothesis properties, & fuzz tests pass pytest.",
            "Monitor detector achieves 80.0% TPR and 6.2% FPR on 57 simulated evaluation clips.",
            "Seeded sweep regression gates enforced in GitHub Actions workflows.",
            "Web Dashboard API, WebSocket, & Chromium E2E flow verified offline with zero console errors.",
            "Custom Semgrep + AST invariants (0 findings), STRIDE threat model, & CycloneDX SBOM built.",
        ],
        accent=C_GREEN,
    )
    _add_card(
        s10, 6.83, 1.55, 5.95, 5.15,
        "Assumptions & Next Pilot Step",
        [
            "Real speaker/mic propagation, OS noise filters, & auditorium echoes vary by hardware.",
            "macOS & Windows execution paths are CI-configured; hardware tested on Linux only so far.",
            "Pricing tiers ($149 kit / $950 pack / per-seat) & school procurement velocity are hypotheses.",
            " ",
            "Immediate Pilot CTA: Run airgap preflight & try the 45-min classroom lesson this week.",
        ],
        accent=C_AMBER,
    )

    out_path = root / "docs" / "startup" / "SonicShield_Lab_Deck.pptx"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    return out_path


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    out = build_deck(root)
    print(f"Generated 10-slide customer deck: {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
