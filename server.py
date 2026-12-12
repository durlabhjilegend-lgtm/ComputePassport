"""ASGI entry point for the hosted Streamlit demo."""

import os
from pathlib import Path
from tempfile import gettempdir

import streamlit as st
from fastapi import FastAPI


os.environ.setdefault(
    "CP_DB_PATH", str(Path(gettempdir()) / "computepassport" / "passport.sqlite3")
)

dashboard = st.App(Path(__file__).with_name("app.py"))
app = FastAPI(lifespan=dashboard.lifespan(), docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/", dashboard)
