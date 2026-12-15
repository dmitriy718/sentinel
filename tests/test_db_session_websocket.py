"""The shared DB-session dependency must work for WebSocket routes, not only HTTP."""

from fastapi import Depends, FastAPI, WebSocket
from fastapi.testclient import TestClient
from sqlalchemy import text

from sentinel.api import deps
from sentinel.models.base import get_engine


def test_get_db_session_resolves_for_websockets(monkeypatch):
    engine = get_engine("sqlite+aiosqlite:///")
    app = FastAPI()
    app.state.engine = engine

    @app.websocket("/ws")
    async def ws(websocket: WebSocket, session=Depends(deps.get_db_session)):
        await websocket.accept()
        value = (await session.execute(text("SELECT 41 + 1"))).scalar_one()
        await websocket.send_json({"value": value})
        await websocket.close()

    with TestClient(app) as client, client.websocket_connect("/ws") as conn:
        assert conn.receive_json() == {"value": 42}
