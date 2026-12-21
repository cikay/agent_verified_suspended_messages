"""Behave hooks.

The step definitions drive the application through the FastAPI TestClient (the
HTTP API). A fresh client is created per scenario and stored on the context.
"""

import os
import sys

# Make the ``app`` package importable when behave runs from the repo root.
SRC = os.path.join(os.path.dirname(__file__), "..", "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402


def before_all(context):
    pass


def before_scenario(context, scenario):
    context.client = TestClient(create_app())
    context.last_reply = None
    context.replies = []


def after_scenario(context, scenario):
    client = getattr(context, "client", None)
    if client is not None:
        client.close()
