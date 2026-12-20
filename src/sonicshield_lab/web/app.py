"""FastAPI application and WebSocket telemetry server for SonicShield Lab."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from importlib import resources
from typing import Annotated, Any, Literal

from sonicshield_lab import __version__
from sonicshield_lab.audio.backends import AudioBackendError, AudioBackendUnavailable, list_audio_devices
from sonicshield_lab.core.bands import resolve_band, resolve_rx_bands
from sonicshield_lab.web.service import (
    MAX_WAV_UPLOAD_BYTES,
    DashboardEngine,
    require_web_deps,
)

STATIC_CONTENT_TYPES: dict[str, str] = {
    "react.production.min.js": "application/javascript; charset=utf-8",
    "react-dom.production.min.js": "application/javascript; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "styles.css": "text/css; charset=utf-8",
}

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "connect-src 'self' ws: wss:; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)


def _read_static_asset(name: str) -> bytes:
    """Load an allowlisted static asset using importlib.resources (wheel & zipapp safe)."""
    return resources.files("sonicshield_lab.web").joinpath("static").joinpath(name).read_bytes()


def create_app(engine: DashboardEngine | None = None) -> Any:
    """Create and configure the local-only SonicShield Lab FastAPI application."""
    require_web_deps()
    from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
    from fastapi.responses import HTMLResponse, Response
    from pydantic import BaseModel, Field, model_validator

    dash = engine if engine is not None else DashboardEngine()

    def _validate_band_inputs(
        *,
        band: str | None,
        mode: str | None,
        f0: float | None,
        f1: float | None,
        allow_auto: bool,
        bit_ms: int | None = None,
    ) -> None:
        if band is not None and mode is not None:
            raise ValueError("Pass either band or mode, not both")
        if (band is not None and band != "custom" or mode is not None) and (f0 is not None or f1 is not None):
            raise ValueError("Cannot combine preset band/mode with custom f0/f1 frequencies")
        if band == "custom" and (f0 is None or f1 is None):
            raise ValueError("Custom band requires both f0 and f1")
        if (f0 is not None) ^ (f1 is not None):
            raise ValueError("Provide both f0 and f1 together")
        sr = int(dash.sample_rate)
        bms = int(bit_ms if bit_ms is not None else dash.bit_ms)
        if f0 is not None and f1 is not None:
            resolve_band(None, f0=f0, f1=f1, sample_rate=sr, bit_ms=bms, emit_warnings=False)
        elif band is not None and band != "custom":
            if allow_auto:
                resolve_rx_bands(band, sample_rate=sr, bit_ms=bms, emit_warnings=False)
            else:
                resolve_band(band, sample_rate=sr, bit_ms=bms, emit_warnings=False)
        elif mode is not None and mode != "both":
            if allow_auto:
                resolve_rx_bands(mode, sample_rate=sr, bit_ms=bms, emit_warnings=False)
            else:
                resolve_band(mode, sample_rate=sr, bit_ms=bms, emit_warnings=False)

    class ProfileUpdateRequest(BaseModel):
        profile: Literal["fast", "standard", "robust", "custom", ""] | None = None
        band: Literal["audible", "normal", "mid", "ultrasonic", "high", "auto", "custom"] | None = None
        mode: Literal["auto", "audible", "mid", "high"] | None = None
        f0: float | None = None
        f1: float | None = None
        bit_ms: int | None = Field(default=None, ge=20, le=500)
        fec: bool | None = None
        scan: Literal["all", "audible", "mid", "ultrasonic"] | None = None
        confidence: float | None = Field(default=None, ge=0.2, le=0.99)

        @model_validator(mode="after")
        def check_band_combination(self) -> Any:
            target_bms = self.bit_ms
            if self.profile == "fast" and target_bms is None:
                target_bms = 30
            elif self.profile == "standard" and target_bms is None:
                target_bms = 50
            elif self.profile == "robust" and target_bms is None:
                target_bms = 100
            _validate_band_inputs(
                band=self.band,
                mode=self.mode,
                f0=self.f0,
                f1=self.f1,
                allow_auto=True,
                bit_ms=target_bms,
            )
            return self

    class TxRequest(BaseModel):
        text: str = Field(..., min_length=1, max_length=512)
        band: Literal["audible", "normal", "mid", "ultrasonic", "high", "custom"] | None = None
        mode: Literal["audible", "mid", "high"] | None = None
        f0: float | None = None
        f1: float | None = None
        fec: bool | None = None
        loopback_only: bool = False
        volume: float = Field(default=0.85, ge=0.01, le=1.0)

        @model_validator(mode="after")
        def check_tx_payload_and_band(self) -> Any:
            if not self.text.strip():
                raise ValueError("Payload text must not be empty")
            _validate_band_inputs(
                band=self.band,
                mode=self.mode,
                f0=self.f0,
                f1=self.f1,
                allow_auto=False,
            )
            return self

    class CheckRequest(BaseModel):
        band: Literal["audible", "normal", "mid", "ultrasonic", "high", "auto", "custom"] | None = None
        mode: Literal["both", "audible", "mid", "high"] | None = None
        f0: float | None = None
        f1: float | None = None
        loopback: bool = True

        @model_validator(mode="after")
        def check_band_combination(self) -> Any:
            _validate_band_inputs(
                band=self.band,
                mode=self.mode,
                f0=self.f0,
                f1=self.f1,
                allow_auto=True,
            )
            return self

    class DemoRequest(BaseModel):
        sample: Literal["audible_demo", "high_fec_demo", "attack_sim"]

    class CaptureRequest(BaseModel):
        action: Literal["start", "stop"]
        source: str | None = Field(default=None, max_length=256)
        backend: str = Field(default="auto", max_length=32)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            dash.shutdown()

    app = FastAPI(
        title="SonicShield Lab Dashboard",
        version=__version__,
        docs_url="/api/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.engine = dash

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("Content-Security-Policy", CSP_HEADER)
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        html_bytes = _read_static_asset("index.html")
        return HTMLResponse(content=html_bytes.decode("utf-8"), media_type="text/html; charset=utf-8")

    @app.get("/favicon.ico")
    async def favicon() -> Response:
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect width="32" height="32" rx="6" fill="#050807"/>'
            '<path d="M16 4l10 4v8c0 6.2-4.3 11.4-10 13-5.7-1.6-10-6.8-10-13V8l10-4z" '
            'fill="#0b120f" stroke="#00e676" stroke-width="2"/>'
            '<circle cx="16" cy="15" r="4" fill="#00e676"/></svg>'
        )
        return Response(content=svg, media_type="image/svg+xml")

    @app.get("/static/{asset_name}")
    async def static_asset(asset_name: str) -> Response:
        content_type = STATIC_CONTENT_TYPES.get(asset_name)
        if content_type is None:
            raise HTTPException(status_code=404, detail="Asset not found")
        payload = _read_static_asset(asset_name)
        return Response(content=payload, media_type=content_type)

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        snap = dash.snapshot()
        return {
            "status": "ok",
            "version": __version__,
            "host": snap["host"],
            "loopback_only": snap["loopback_only"],
            "capture_running": snap["capture_running"],
            "demo_presets": snap["demo_presets"],
        }

    @app.get("/api/state")
    async def api_state() -> dict[str, Any]:
        return dash.snapshot()

    @app.get("/api/devices")
    async def api_devices() -> dict[str, Any]:
        devices = [
            {
                "backend": d.backend,
                "id": d.id,
                "name": d.name,
                "direction": d.direction,
                "is_monitor": d.is_monitor,
                "note": d.note,
            }
            for d in list_audio_devices()
        ]
        return {"devices": devices}

    @app.post("/api/profile")
    async def api_profile(body: ProfileUpdateRequest) -> dict[str, Any]:
        try:
            return dash.update_profile(
                profile=body.profile,
                band=body.band,
                f0=body.f0,
                f1=body.f1,
                mode=body.mode,
                bit_ms=body.bit_ms,
                fec=body.fec,
                scan=body.scan,
                confidence=body.confidence,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/tx")
    async def api_tx(body: TxRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                dash.transmit_text,
                body.text,
                band=body.band,
                f0=body.f0,
                f1=body.f1,
                mode=body.mode,
                fec=body.fec,
                loopback_only=body.loopback_only,
                volume=body.volume,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (AudioBackendUnavailable, AudioBackendError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/check")
    async def api_check(body: CheckRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                dash.run_link_check,
                band=body.band,
                f0=body.f0,
                f1=body.f1,
                mode=body.mode,
                loopback=body.loopback,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/demo")
    async def api_demo(body: DemoRequest) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(dash.run_demo_preset, body.sample)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/wav/upload")
    async def api_wav_upload(file: Annotated[UploadFile, File()]) -> dict[str, Any]:
        raw = await file.read(MAX_WAV_UPLOAD_BYTES + 1)
        if len(raw) > MAX_WAV_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"WAV upload exceeds {MAX_WAV_UPLOAD_BYTES // (1024 * 1024)} MiB limit",
            )
        try:
            return await asyncio.to_thread(dash.process_wav_bytes, raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/capture")
    async def api_capture(body: CaptureRequest) -> dict[str, Any]:
        try:
            if body.action == "start":
                return await asyncio.to_thread(dash.start_capture, source=body.source, backend=body.backend)
            return await asyncio.to_thread(dash.stop_capture)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (AudioBackendUnavailable, AudioBackendError) as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/history")
    async def api_history() -> dict[str, Any]:
        snap = dash.snapshot()
        return {"messages": snap["messages"], "alerts": snap["alerts"]}

    @app.post("/api/history/clear")
    async def api_history_clear() -> dict[str, Any]:
        return dash.clear_history()

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket) -> None:
        await websocket.accept()
        loop = asyncio.get_running_loop()
        queue = dash.subscribe(loop)
        try:
            await websocket.send_json(dash.snapshot())

            async def _sender() -> None:
                while True:
                    msg = await queue.get()
                    await websocket.send_json(msg)

            async def _receiver() -> None:
                while True:
                    raw = await websocket.receive_text()
                    try:
                        parsed = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(parsed, dict) and parsed.get("type") == "ping":
                        await websocket.send_json({"type": "pong"})

            send_task = asyncio.create_task(_sender())
            recv_task = asyncio.create_task(_receiver())
            done, pending = await asyncio.wait(
                {send_task, recv_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            for task in done:
                exc = task.exception()
                if exc is not None and not isinstance(exc, WebSocketDisconnect):
                    raise exc
        except WebSocketDisconnect:
            pass
        finally:
            dash.unsubscribe(loop, queue)

    return app
