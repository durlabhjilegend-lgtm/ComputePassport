"""ASGI entry point for the hosted Streamlit demo."""

import os
from pathlib import Path
from tempfile import gettempdir

import streamlit as st
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse


os.environ.setdefault(
    "CP_DB_PATH", str(Path(gettempdir()) / "computepassport" / "passport.sqlite3")
)

dashboard = st.App(Path(__file__).with_name("app.py"))
app = FastAPI(lifespan=dashboard.lifespan(), docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/", response_class=HTMLResponse)
async def landing(request: Request):
    if any(key in request.query_params for key in ("scenario", "page", "payment_demo")):
        return RedirectResponse(f"/dashboard/?{request.url.query}", status_code=307)
    return HTMLResponse(Path(__file__).with_name("landing.html").read_text(encoding="utf-8"))


@app.get("/dashboard")
async def dashboard_redirect(request: Request):
    query = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/dashboard/{query}", status_code=307)


class DashboardRoutes:
    async def __call__(self, scope, receive, send):
        scope = dict(scope)
        scope["path"] = scope["path"][len("/dashboard"):] or "/"
        scope["raw_path"] = scope["path"].encode("utf-8")
        await dashboard(scope, receive, send)


app.mount("/dashboard", DashboardRoutes())
app.mount("/", dashboard)
