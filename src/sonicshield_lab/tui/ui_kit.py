"""Shared projector-safe SIGINT UI toolkit: color tokens, Unicode width/safety, meters, and box drawing."""

from __future__ import annotations

import contextlib
import math
import os
import re
import select
import sys
import unicodedata
from collections.abc import Iterable
from typing import Any

# ---------------------------------------------------------------------------
# Named Color Tokens (Obsidian / Phosphor SIGINT high-contrast projector palette)
# ---------------------------------------------------------------------------

BG_VOID = "\x1b[48;2;4;7;8m"
BG_PANEL = "\x1b[48;2;7;13;15m"
BG_BANNER_IDLE = "\x1b[48;2;14;24;24m"
BG_BANNER_LOCK = "\x1b[48;2;0;46;64m"
BG_BANNER_OK = "\x1b[48;2;0;62;34m"
BG_BANNER_ERR = "\x1b[48;2;78;14;28m"

BG_BADGE_OK = "\x1b[48;2;0;88;48m"
BG_BADGE_LOCK = "\x1b[48;2;0;78;104m"
BG_BADGE_WARN = "\x1b[48;2;96;62;6m"
BG_BADGE_ERR = "\x1b[48;2;114;18;42m"
BG_BADGE_IDLE = "\x1b[48;2;24;40;38m"

FG_MATRIX = "\x1b[38;2;0;255;136m"
FG_PHOSPHOR = "\x1b[38;2;235;255;244m"
FG_CYAN = "\x1b[38;2;40;235;255m"
FG_AMBER = "\x1b[38;2;255;196;64m"
FG_CRIMSON = "\x1b[38;2;255;82;118m"
FG_MID = "\x1b[38;2;152;208;182m"
FG_SLATE = "\x1b[38;2;104;146;132m"
FG_DIM_BAND = "\x1b[38;2;74;106;94m"

BOLD = "\x1b[1m"
DIM = "\x1b[2m"
RESET = "\x1b[0m"

SPECTRUM_GLYPHS = " ▁▂▃▄▅▆▇█"
WATERFALL_GLYPHS = " ░▒▓█"
SCAN_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

_ANSI_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")
_ANSI_ANY_RE = re.compile(r"\x1b(?:\[[0-9;?]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\)|.)")
_ANSI_TOKEN_RE = re.compile(r"(\x1b\[[0-9;]*m)|(.)", re.DOTALL)


# ---------------------------------------------------------------------------
# Unicode display width, ANSI clipping/padding, and terminal sanitization
# ---------------------------------------------------------------------------


def char_display_width(ch: str) -> int:
    """Return terminal cell width (0, 1, or 2) for a single Unicode character."""
    if not ch or ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F:
        return 0
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def strip_ansi(text: str) -> str:
    """Remove ANSI SGR escape sequences from text."""
    return _ANSI_SGR_RE.sub("", text)


def display_width(text: str) -> int:
    """Compute visible terminal column width of text (ignoring ANSI SGR sequences)."""
    return sum(char_display_width(ch) for ch in strip_ansi(text))


visible_len = display_width


def printable_text(text: str) -> str:
    """Strip escape sequences and replace control chars so raw payloads cannot corrupt the HUD."""
    cleaned = _ANSI_ANY_RE.sub("", text)
    out: list[str] = []
    for ch in cleaned:
        code = ord(ch)
        if code < 32 or 0x7F <= code <= 0x9F or not ch.isprintable():
            out.append("\u00b7")
        else:
            out.append(ch)
    return "".join(out)


sanitize_terminal_text = printable_text


def clip_ansi(text: str, max_width: int, *, ellipsis: str = "") -> str:
    """Clip text with ANSI SGR sequences cleanly to max_width visible terminal columns."""
    if max_width <= 0:
        return ""
    if display_width(text) <= max_width:
        return text

    ell_w = display_width(ellipsis) if ellipsis else 0
    if ellipsis and max_width <= ell_w:
        ellipsis = ""
        ell_w = 0
    target_w = max_width - ell_w

    out: list[str] = []
    width = 0
    has_active_sgr = False
    for match in _ANSI_TOKEN_RE.finditer(text):
        seq, ch = match.group(1), match.group(2)
        if seq is not None:
            out.append(seq)
            has_active_sgr = seq != RESET
            continue
        assert ch is not None
        cw = char_display_width(ch)
        if width + cw > target_w:
            break
        out.append(ch)
        width += cw
    if has_active_sgr:
        out.append(RESET)
    if ellipsis:
        out.append(ellipsis)
    return "".join(out)


def fit_width(
    text: str,
    width: int,
    *,
    fill: str = " ",
    ellipsis: str = "",
    align: str = "left",
) -> str:
    """Clip and pad ANSI-styled text to an exact visible terminal column width."""
    if width <= 0:
        return ""
    clipped = clip_ansi(text, width, ellipsis=ellipsis)
    vis = display_width(clipped)
    if vis >= width:
        return clipped
    gap = width - vis
    if align == "center":
        left_pad = gap // 2
        right_pad = gap - left_pad
        return (fill * left_pad) + clipped + (fill * right_pad)
    if align == "right":
        return (fill * gap) + clipped
    return clipped + (fill * gap)


pad_ansi = fit_width


def wrap_text(text: str, width: int) -> list[str]:
    """Wrap plain text by terminal display cells so emoji/CJK lines never overflow boxes."""
    if width <= 1:
        return [clip_ansi(text, max(0, width))] if text else [""]
    if not text:
        return [""]

    lines: list[str] = []
    for raw_line in text.splitlines() or [""]:
        if display_width(raw_line) <= width:
            lines.append(raw_line)
            continue
        cur: list[str] = []
        cur_w = 0
        last_space_idx: int | None = None
        for ch in raw_line:
            cw = char_display_width(ch)
            if cur_w + cw > width and cur:
                if last_space_idx is not None and last_space_idx > 0:
                    lines.append("".join(cur[:last_space_idx]).rstrip())
                    rem = cur[last_space_idx + 1 :]
                    cur = rem
                    cur_w = sum(char_display_width(c) for c in cur)
                    last_space_idx = None
                    for idx, c in enumerate(cur):
                        if c == " ":
                            last_space_idx = idx
                    if cur_w + cw <= width:
                        if ch == " ":
                            last_space_idx = len(cur)
                        cur.append(ch)
                        cur_w += cw
                        continue
                if cur_w + cw > width and cur:
                    lines.append("".join(cur))
                    cur = []
                    cur_w = 0
                    last_space_idx = None
            if ch == " ":
                last_space_idx = len(cur)
            cur.append(ch)
            cur_w += cw
        if cur:
            lines.append("".join(cur))
    return lines or [""]


# ---------------------------------------------------------------------------
# Styling, badges, meters, and spectral widgets
# ---------------------------------------------------------------------------


def paint(text: str, *styles: str, use_color: bool = True) -> str:
    """Apply ANSI style sequences to text when color is enabled."""
    if not use_color:
        return text
    prefix = "".join(s for s in styles if s)
    if not prefix:
        return text
    return f"{prefix}{text}{RESET}"


def reapply_bg(text: str, bg: str) -> str:
    """Restore panel background color immediately after any inner ANSI reset."""
    return text.replace(RESET, RESET + bg)


def badge(label: str, fg: str, bg: str, *, use_color: bool = True) -> str:
    """Render a compact tactical status pill badge."""
    if not use_color:
        return f"[{label}]"
    return f"{bg}{BOLD}{fg} {label} {RESET}"


def format_meter(
    norm: float,
    width: int = 12,
    *,
    filled_char: str = "█",
    empty_char: str = "░",
) -> str:
    """Format a normalized 0..1 bar meter."""
    clamped = max(0.0, min(1.0, norm))
    filled = int(round(clamped * width))
    return (filled_char * filled) + (empty_char * (width - filled))


def zoned_meter(
    norm: float,
    width: int = 16,
    *,
    use_color: bool = True,
    filled_char: str = "█",
    empty_char: str = "░",
) -> str:
    """Render a level meter colored by green/amber/red signal zones."""
    if width <= 0:
        return ""
    clamped = max(0.0, min(1.0, norm))
    filled = int(round(clamped * width))
    if not use_color:
        return (filled_char * filled) + (empty_char * (width - filled))

    parts: list[str] = []
    for idx in range(width):
        pos = (idx + 1) / float(width)
        if idx < filled:
            if pos > 0.88:
                color = FG_CRIMSON
            elif pos > 0.65:
                color = FG_AMBER
            else:
                color = FG_MATRIX
            parts.append(f"{color}{filled_char}")
        else:
            parts.append(f"{FG_SLATE}{empty_char}")
    parts.append(RESET)
    return "".join(parts)


def resample_bins(bins: list[float], target_len: int) -> list[float]:
    """Resample normalized spectrum bins to target_len preserving peaks."""
    if target_len <= 0:
        return []
    if not bins:
        return [0.0] * target_len
    src_len = len(bins)
    if src_len == target_len:
        return [max(0.0, min(1.0, v)) for v in bins]
    out: list[float] = []
    if src_len > target_len:
        for i in range(target_len):
            lo = int(i * src_len / target_len)
            hi = max(lo + 1, int((i + 1) * src_len / target_len))
            out.append(max(0.0, min(1.0, max(bins[lo:hi]))))
        return out
    for i in range(target_len):
        pos = (i * (src_len - 1)) / max(1, target_len - 1)
        idx = int(pos)
        frac = pos - idx
        val = (bins[idx] * (1.0 - frac) + bins[idx + 1] * frac) if (idx + 1 < src_len) else bins[idx]
        out.append(max(0.0, min(1.0, val)))
    return out


def _heat_fg(norm: float, *, dimmed: bool = False) -> str:
    """Map normalized intensity [0..1] to phosphor/cyber threat heat color."""
    if dimmed:
        return FG_SLATE if norm >= 0.35 else FG_DIM_BAND
    if norm >= 0.82:
        return FG_AMBER
    if norm >= 0.55:
        return FG_CYAN
    if norm >= 0.22:
        return FG_MATRIX
    return FG_SLATE


def tone_marker_columns(
    f0: float,
    f1: float,
    *,
    vis_low: float,
    vis_high: float,
    width: int,
) -> tuple[int, int]:
    """Return 0-based ``(col0, col1)`` indices marking ``f0`` and ``f1`` within ``width``."""
    if width <= 1:
        return (0, 0)
    span = max(1e-6, float(vis_high) - float(vis_low))
    c0 = max(0, min(width - 1, int(round(((float(f0) - float(vis_low)) / span) * (width - 1)))))
    c1 = max(0, min(width - 1, int(round(((float(f1) - float(vis_low)) / span) * (width - 1)))))
    if c0 == c1:
        c1 = min(width - 1, c0 + 1) if c0 + 1 < width else max(0, c0 - 1)
    return (c0, c1)


def _marker_styles(
    col: int,
    marker_cols: tuple[int, int] | None,
    *,
    use_color: bool,
    dimmed: bool,
) -> tuple[bool, str]:
    if marker_cols is None:
        return False, ""
    c0, c1 = marker_cols
    if col == c0:
        if not use_color or dimmed:
            return True, ""
        return True, f"{BG_BADGE_OK}{FG_MATRIX}"
    if col == c1:
        if not use_color or dimmed:
            return True, ""
        return True, f"{BG_BADGE_LOCK}{FG_CYAN}"
    return False, ""


def format_color_spectrum(
    bins: list[float],
    width: int,
    *,
    use_color: bool = True,
    dimmed: bool = False,
    marker_cols: tuple[int, int] | None = None,
) -> str:
    """Render a heat-colored single-row FFT spectrum bar graph with optional f0/f1 markers."""
    sampled = resample_bins(bins, width)
    max_idx = len(SPECTRUM_GLYPHS) - 1
    parts: list[str] = []
    for col, val in enumerate(sampled):
        idx = max(0, min(max_idx, int(round(val * max_idx))))
        marked, mark_style = _marker_styles(col, marker_cols, use_color=use_color, dimmed=dimmed)
        glyph = "╵" if (marked and idx == 0) else SPECTRUM_GLYPHS[idx]
        if use_color:
            if mark_style:
                parts.append(f"{mark_style}{glyph}{RESET}")
            else:
                parts.append(f"{_heat_fg(val, dimmed=dimmed)}{glyph}")
        else:
            parts.append(glyph)
    if use_color:
        parts.append(RESET)
    return "".join(parts)


def format_waterfall_row(
    bins: list[float],
    width: int,
    *,
    use_color: bool = True,
    dimmed: bool = False,
    marker_cols: tuple[int, int] | None = None,
) -> str:
    """Render one horizontal spectral waterfall slice with optional f0/f1 markers."""
    sampled = resample_bins(bins, width)
    max_idx = len(WATERFALL_GLYPHS) - 1
    parts: list[str] = []
    for col, val in enumerate(sampled):
        idx = max(0, min(max_idx, int(round(val * max_idx))))
        marked, mark_style = _marker_styles(col, marker_cols, use_color=use_color, dimmed=dimmed)
        glyph = "┆" if (marked and idx == 0) else WATERFALL_GLYPHS[idx]
        if use_color and (idx > 0 or mark_style):
            if mark_style:
                parts.append(f"{mark_style}{glyph}{RESET}")
            else:
                parts.append(f"{_heat_fg(val, dimmed=dimmed)}{glyph}")
        else:
            parts.append(glyph)
    if use_color:
        parts.append(RESET)
    return "".join(parts)


class NonBlockingKeyReader:
    """Safe non-blocking single-key TTY reader; complete no-op when stdin is not a TTY."""

    def __init__(self) -> None:
        self._fd: int | None = None
        self._old_attrs: Any = None
        self._win32 = sys.platform == "win32"

    def __enter__(self) -> NonBlockingKeyReader:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return self
        if os.name == "posix":
            try:
                import termios
                import tty

                fd = sys.stdin.fileno()
                old = termios.tcgetattr(fd)
                tty.setcbreak(fd)
                self._fd = fd
                self._old_attrs = old
            except (OSError, ImportError, AttributeError):
                self._fd = None
                self._old_attrs = None
        return self

    def poll_key(self) -> str | None:
        """Return lowercase single keypress if buffered on an interactive TTY, else None."""
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return None
        if self._win32:  # pragma: no cover - Windows-only console path
            try:
                import msvcrt

                if msvcrt.kbhit():  # type: ignore[attr-defined]
                    ch = msvcrt.getwch()  # type: ignore[attr-defined]
                    return ch.lower() if isinstance(ch, str) else None
            except OSError:
                return None
            return None
        if self._fd is None:
            return None
        try:
            ready, _, _ = select.select([self._fd], [], [], 0.0)
            if not ready:
                return None
            raw = os.read(self._fd, 1)
            if not raw:
                return None
            return raw.decode("utf-8", errors="ignore").lower()
        except OSError:
            return None

    def __exit__(self, *_: object) -> None:
        if self._fd is not None and self._old_attrs is not None and os.name == "posix":
            with contextlib.suppress(OSError, ImportError):
                import termios

                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old_attrs)
        self._fd = None
        self._old_attrs = None


def format_scope_trace(
    scores: Iterable[float],
    width: int,
    *,
    use_color: bool = True,
    dimmed: bool = False,
) -> str:
    """Render FSK discriminator scores [-1..+1] as a live digital oscilloscope trace."""
    vals = list(scores)[-width:]
    if len(vals) < width:
        vals = ([0.0] * (width - len(vals))) + vals
    parts: list[str] = []
    fg1 = FG_DIM_BAND if dimmed else FG_CYAN
    fg0 = FG_DIM_BAND if dimmed else FG_MATRIX
    fg_mid = FG_DIM_BAND if dimmed else FG_SLATE
    for score in vals:
        if score >= 0.15:
            parts.append(f"{fg1}▀" if use_color else "▀")
        elif score <= -0.15:
            parts.append(f"{fg0}▄" if use_color else "▄")
        else:
            parts.append(f"{fg_mid}─" if use_color else "─")
    if use_color:
        parts.append(RESET)
    return "".join(parts)


def format_hex_ascii_lines(
    raw_bytes: bytes | list[int],
    *,
    bytes_per_row: int = 8,
    max_rows: int = 3,
    expected_len: int = 0,
) -> list[tuple[str, str, str]]:
    """Build xxd-style (offset, hex_cells, ascii_cells) rows for a packet dissector."""
    data = list(raw_bytes)
    total = max(len(data), expected_len)
    if total == 0:
        return []
    start_row = max(0, ((len(data) - 1) // bytes_per_row) - max_rows + 1) if data else 0
    rows: list[tuple[str, str, str]] = []
    for row_idx in range(start_row, start_row + max_rows):
        offset = row_idx * bytes_per_row
        if offset >= total:
            break
        hex_cells: list[str] = []
        ascii_cells: list[str] = []
        for col in range(bytes_per_row):
            idx = offset + col
            if idx < len(data):
                b = data[idx] & 0xFF
                hex_cells.append(f"{b:02X}")
                ascii_cells.append(chr(b) if 32 <= b <= 126 else ".")
            elif idx < total:
                hex_cells.append("..")
                ascii_cells.append(" ")
            else:
                hex_cells.append("  ")
                ascii_cells.append(" ")
        rows.append((f"{offset:04X}", " ".join(hex_cells), "".join(ascii_cells)))
    return rows


def format_uptime(elapsed_sec: float) -> str:
    """Format elapsed seconds as HH:MM:SS."""
    secs = max(0, int(elapsed_sec))
    hours, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    return f"{hours:02d}:{mins:02d}:{s:02d}"


def snr_to_db(snr: float) -> float:
    """Convert linear amplitude SNR ratio to decibels."""
    return 20.0 * math.log10(max(snr, 1e-4))


# ---------------------------------------------------------------------------
# Pure Box-Drawing Primitives (exact width guaranteed)
# ---------------------------------------------------------------------------


def box_top(
    width: int,
    *,
    border_fg: str = FG_SLATE,
    bg: str = BG_VOID,
    use_color: bool = True,
) -> str:
    """Render top border line of width terminal columns."""
    line = "╔" + ("═" * max(0, width - 2)) + "╗"
    return f"{bg}{border_fg}{line}{RESET}" if use_color else line


def box_bot(
    width: int,
    *,
    border_fg: str = FG_SLATE,
    bg: str = BG_VOID,
    use_color: bool = True,
) -> str:
    """Render bottom border line of width terminal columns."""
    line = "╚" + ("═" * max(0, width - 2)) + "╝"
    return f"{bg}{border_fg}{line}{RESET}" if use_color else line


def box_row(
    inner: str,
    width: int,
    *,
    border_fg: str = FG_SLATE,
    bg: str = BG_VOID,
    use_color: bool = True,
    ellipsis: str = "",
    align: str = "left",
) -> str:
    """Render one bordered box line padded/clipped to exact column width."""
    inner_w = max(0, width - 4)
    clean_inner = inner if use_color else strip_ansi(inner)
    fitted = fit_width(clean_inner, inner_w, ellipsis=ellipsis, align=align)
    if not use_color:
        return f"║ {fitted} ║"
    body = reapply_bg(fitted, bg)
    return f"{bg}{border_fg}║{RESET}{bg} {body} {border_fg}║{RESET}"


def box_split_row(
    left: str,
    right: str,
    left_w: int,
    right_w: int,
    *,
    border_fg: str = FG_SLATE,
    bg: str = BG_VOID,
    use_color: bool = True,
) -> str:
    """Render a two-column split box row aligned to (left_w, right_w)."""
    left_fit = fit_width(left if use_color else strip_ansi(left), left_w)
    right_fit = fit_width(right if use_color else strip_ansi(right), right_w)
    if not use_color:
        return f"║ {left_fit} │ {right_fit} ║"
    l_body = reapply_bg(left_fit, bg)
    r_body = reapply_bg(right_fit, bg)
    return (
        f"{bg}{border_fg}║{RESET}{bg} {l_body} "
        f"{border_fg}│{RESET}{bg} {r_body} {border_fg}║{RESET}"
    )


def box_rule(
    title: str,
    width: int,
    *,
    border_fg: str = FG_SLATE,
    title_fg: str = FG_CYAN,
    bg: str = BG_VOID,
    join_char: str | None = None,
    join_left_w: int = 0,
    use_color: bool = True,
) -> str:
    """Render a double-line horizontal section divider, optionally aligned to a split column."""
    span = max(0, width - 2)
    if join_char is not None and join_left_w > 0:
        left_span = join_left_w + 2
        right_span = max(0, span - left_span - 1)
        t_clip = clip_ansi(title, max(0, left_span - 3)) if title else ""
        t_vis = display_width(t_clip)
        raw_title = f"═ {t_clip} " if t_clip else ""
        left_fill = "═" * max(0, left_span - (t_vis + 3 if t_clip else 0))
        right_fill = "═" * right_span
        if not use_color:
            return f"╠{raw_title}{left_fill}{join_char}{right_fill}╣"
        t_styled = (
            f"{border_fg}═ {BOLD}{title_fg}{t_clip}{RESET}{bg}{border_fg} "
            if t_clip
            else ""
        )
        return f"{bg}{border_fg}╠{t_styled}{left_fill}{join_char}{right_fill}╣{RESET}"

    if not title:
        bar = "═" * span
        return f"{bg}{border_fg}╠{bar}╣{RESET}" if use_color else f"╠{bar}╣"

    t_clean = clip_ansi(title, max(0, span - 4))
    fill = "═" * max(0, span - display_width(t_clean) - 3)
    if not use_color:
        return f"╠═ {t_clean} {fill}╣"
    return (
        f"{bg}{border_fg}╠═ {BOLD}{title_fg}{t_clean}{RESET}"
        f"{bg}{border_fg} {fill}╣{RESET}"
    )


def box_split_rule(
    left_title: str,
    right_title: str,
    left_w: int,
    right_w: int,
    *,
    border_fg: str = FG_SLATE,
    title_fg: str = FG_CYAN,
    bg: str = BG_VOID,
    use_color: bool = True,
) -> str:
    """Render a double-line split section divider aligned with box_split_row."""
    left_span = left_w + 2
    right_span = right_w + 2
    lt = clip_ansi(left_title, max(0, left_span - 3))
    rt = clip_ansi(right_title, max(0, right_span - 3))
    l_fill = "═" * max(0, left_span - display_width(lt) - 3)
    r_fill = "═" * max(0, right_span - display_width(rt) - 3)
    if not use_color:
        return f"╠═ {lt} {l_fill}╤═ {rt} {r_fill}╣"
    return (
        f"{bg}{border_fg}╠═ {BOLD}{title_fg}{lt}{RESET}{bg}{border_fg} {l_fill}"
        f"╤═ {BOLD}{title_fg}{rt}{RESET}{bg}{border_fg} {r_fill}╣{RESET}"
    )
