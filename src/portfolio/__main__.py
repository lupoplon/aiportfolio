"""Run a local single-workspace application. Secrets are read only from environment."""

from __future__ import annotations

import os
from pathlib import Path


def load_env(path=Path(".env")):
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def main():
    load_env()
    import uvicorn

    from .config import Catalog
    from .data import Repository
    from .service import Application
    from .web import create_app

    catalog = Catalog(os.getenv("PORTFOLIO_CATALOG") or None)
    database = Path(os.getenv("PORTFOLIO_DB", "runtime/portfolio.sqlite"))
    os.environ.setdefault("PORTFOLIO_FORECAST_MODEL", str(database.parent / "forecast-models"))
    service = Application(Repository(database, catalog))
    demo_dir = os.getenv("PORTFOLIO_DEMO_DIR")
    uvicorn.run(
        create_app(service, demo_root=Path(demo_dir).resolve() if demo_dir else None),
        host="127.0.0.1",
        port=int(os.getenv("PORTFOLIO_PORT", "5000")),
    )


if __name__ == "__main__":
    main()
