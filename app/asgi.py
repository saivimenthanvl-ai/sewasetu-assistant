# -*- coding: utf-8 -*-
"""
ASGI Entrypoint for Sewa Setu.
Routes:
- /citizen/mcp  -> Citizen MCP Server
- /officer/mcp  -> Officer MCP Server
- /*            -> Flask Web Portal (WSGI via a2wsgi)
"""

import os
from contextlib import asynccontextmanager
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.responses import RedirectResponse
from a2wsgi import WSGIMiddleware

from app import app as flask_app
import citizen_mcp_server
import officer_mcp_server

# Initialize FastMCP Starlette apps
citizen_starlette = citizen_mcp_server.create_citizen_app()
officer_starlette = officer_mcp_server.create_officer_app()

flask_asgi = WSGIMiddleware(flask_app)


@asynccontextmanager
async def lifespan(app):
    async with citizen_mcp_server.citizen_mcp.session_manager.run():
        async with officer_mcp_server.officer_mcp.session_manager.run():
            yield


# Handler for redirecting /citizen/mcp -> /citizen/mcp/
async def citizen_redirect(request):
    return RedirectResponse(url="/citizen/mcp/", status_code=307)

async def officer_redirect(request):
    return RedirectResponse(url="/officer/mcp/", status_code=307)


routes = [
    Route("/citizen/mcp", citizen_redirect, methods=["GET", "POST", "OPTIONS", "DELETE"]),
    Mount("/citizen/mcp", app=citizen_starlette),
    Route("/officer/mcp", officer_redirect, methods=["GET", "POST", "OPTIONS", "DELETE"]),
    Mount("/officer/mcp", app=officer_starlette),
    Mount("/", app=flask_asgi),
]

application = Starlette(routes=routes, lifespan=lifespan)

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("asgi:application", host="0.0.0.0", port=port, reload=False)
