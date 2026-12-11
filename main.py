"""Yuritrade 独立后端入口（v228）——替代 `vibe-trading serve :8899`。

本机验证：python main.py → http://127.0.0.1:8899
生产（systemd）：ExecStart=<venv>/bin/python <repo>/main.py（WorkingDirectory=<repo>）
"""
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from agent.src.api.assistant_routes import register_assistant_routes
from agent.src.market_assistant.web_auth import (
    require_local_or_auth,
    require_settings_write_auth,
)

_ROOT = Path(__file__).resolve().parent
_DIST = Path(os.environ.get("FRONTEND_DIST", _ROOT / "frontend" / "dist"))

app = FastAPI(title="yuritrade", docs_url=None, openapi_url=None, redoc_url=None)

_origins = [o.strip() for o in os.environ.get(
    "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_assistant_routes(
    app,
    require_local_or_auth,
    require_settings_write_auth,
    db_path=os.environ.get("YURITRADE_DB") or None,
)

if (_DIST / "index.html").exists():
    _assets = _DIST / "assets"
    if _assets.exists():
        app.mount("/assets", StaticFiles(directory=_assets), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def _spa(full_path: str):
        # 非 API 路径一律回退 index.html（React Router 接管）；API 路由已先行注册
        return FileResponse(_DIST / "index.html")
else:
    @app.get("/", include_in_schema=False)
    def _no_dist():
        return {"detail": f"frontend dist not found (FRONTEND_DIST={_DIST})"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8899")))
