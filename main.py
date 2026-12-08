"""Run LightByte (Python/FastAPI) locally with Uvicorn."""

from __future__ import annotations

import uvicorn


def main() -> None:
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=8000,
        http="httptools",
        backlog=2048,
        reload=False,
    )


if __name__ == "__main__":
    main()
