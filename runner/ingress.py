"""A separate, webhook-only listener for the temporary HTTPS tunnel."""
from starlette.responses import Response
from .main import app as api


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        return await api(scope, receive, send)
    if scope["type"] == "websocket":
        return await send({"type": "websocket.close"})
    if scope["method"] != "POST" or scope["path"] != "/webhooks/github":
        return await Response(status_code=404)(scope, receive, send)
    headers = [(k, v) for k, v in scope["headers"] if k.lower() != b"host"]
    headers.append((b"host", b"localhost"))
    return await api(dict(scope, headers=headers), receive, send)
