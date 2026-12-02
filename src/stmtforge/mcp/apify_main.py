"""Apify Actor entry point (Standby mode): stateless StmtForge MCP with pay-per-event billing.

Apify authenticates callers with their Apify token and bills the events in
.actor/pay_per_event.json; nothing a user sends is stored.
"""

from __future__ import annotations

import asyncio
import os


async def main() -> None:
    import uvicorn
    from apify import Actor

    from stmtforge.mcp.billing import ApifyBilling
    from stmtforge.mcp.server import build_public_http_app

    async with Actor:
        if os.getenv("APIFY_META_ORIGIN") != "STANDBY":
            await Actor.exit(status_message="Run this Actor in Standby mode and connect an "
                                            "MCP client to its URL at /mcp.")
            return
        app = build_public_http_app(ApifyBilling())
        port = Actor.configuration.web_server_port
        Actor.log.info(f"StmtForge MCP listening on :{port}/mcp")
        server = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning"))
        await server.serve()


if __name__ == "__main__":
    asyncio.run(main())
