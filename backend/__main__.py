from __future__ import annotations

import os

import uvicorn


def main() -> None:
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8787"))
    uvicorn.run(
        "backend.main:app",
        host=host,
        port=port,
        reload=False,
        timeout_graceful_shutdown=8,
    )


if __name__ == "__main__":
    main()
