import urllib.request
from typing import Any


def bad_net(app: Any, uvicorn: Any, CORSMiddleware: Any, url: str) -> None:
    # ruleid: sonicshield-unsafe-network-defaults
    uvicorn.run(app, host="0.0.0.0", port=8000)
    # ruleid: sonicshield-unsafe-network-defaults
    app.add_middleware(CORSMiddleware, allow_origins=["*"])
    # ruleid: sonicshield-unsafe-network-defaults
    urllib.request.urlopen(url)


def safe_net(app: Any, uvicorn: Any) -> None:
    # ok: sonicshield-unsafe-network-defaults
    uvicorn.run(app, host="127.0.0.1", port=8765)
