"""Local UI verification fixture, separate from production model configuration."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import tempfile

import uvicorn

from eda_agent.fixtures import credit_bundle
from eda_agent.offline_planner import ScriptedPlanner
from portfolio.config import Catalog
from portfolio.data import Repository
from portfolio.service import Application
from portfolio.web import create_app

if __name__ == "__main__":
    import os

    os.environ["EDA_MVP_ENABLED"] = "1"
    with tempfile.TemporaryDirectory(prefix="portfolio-ui-") as tmp:
        app = Application(Repository(Path(tmp) / "ui.sqlite", Catalog()), ScriptedPlanner())
        app.upload(credit_bundle("S0"))
        uvicorn.run(create_app(app), host="127.0.0.1", port=8766)
