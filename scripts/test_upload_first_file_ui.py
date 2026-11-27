"""Browser acceptance on a fresh preparation database."""

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.async_api import async_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from test_unified_applications import unified_sources


def serve(port):
    import uvicorn

    from eda_agent.offline_planner import ScriptedPlanner
    from portfolio.config import Catalog
    from portfolio.data import Repository
    from portfolio.service import Application
    from portfolio.web import create_app

    with tempfile.TemporaryDirectory() as work:
        os.environ["EDA_MVP_ENABLED"] = "0"
        app = Application(Repository(Path(work) / "upload.sqlite", Catalog()), ScriptedPlanner())
        demo_root = Path(work) / "snapshots"
        june = demo_root / "2026-06-30"
        june.mkdir(parents=True)
        for kind, content in unified_sources().items():
            (june / f"{kind}.csv").write_bytes(
                content.replace(b"2026-01-31", b"2026-06-30").replace(b"2026-01-", b"2026-06-")
            )
        uvicorn.run(
            create_app(app, demo_root=demo_root), host="127.0.0.1", port=port, log_level="error"
        )


async def verify(base):
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]
        )
        page = await browser.new_page(viewport={"width": 430, "height": 750})
        for _ in range(25):
            try:
                await page.goto(base + "/prepare", timeout=1000)
                break
            except Exception:
                await asyncio.sleep(.2)
        else:
            raise RuntimeError("Fixture server did not start")

        await expect(page.get_by_label("Загрузить Заявки и выдачи")).to_be_enabled()
        async def batches():
            response = await page.request.get(base + "/api/preparation")
            return (await response.json())["batches"]
        assert await batches() == []

        files = unified_sources()
        for kind, title in [("applications", "Заявки и выдачи"), ("monthly", "Срезы портфеля"),
                            ("overdue", "Просрочки")]:
            await page.get_by_label("Загрузить " + title).set_input_files({
                "name": kind + ".csv", "mimeType": "text/csv", "buffer": files[kind],
            })
            await expect(page.get_by_role("status")).to_contain_text(title + ": файл сохранён")
        await page.get_by_role("button", name="Собрать витрину").click()
        await expect(page.locator("#batches option:checked")).to_have_text("Снимок на 31.01.2026")
        assert len(await batches()) == 1
        await page.get_by_role("button", name="Создать набор").click()
        await expect(page.locator("#batches option:checked")).to_have_text("Новый набор")
        await page.locator("#batchName").fill("Мой набор")
        await page.get_by_role("button", name="Создать набор").click()
        await expect(page.locator("#batches option:checked")).to_have_text("Мой набор")
        assert len(await batches()) == 3

        await expect(page.get_by_label("Снимок на сервере")).to_have_value("2026-06-30")
        await page.get_by_role("button", name="Загрузить в новый набор").click()
        await expect(page.get_by_role("status")).to_contain_text("загружен с сервера")
        await expect(page.locator("#batches option:checked")).to_have_text("Демо · 30.06.2026")
        await page.get_by_role("button", name="Собрать витрину").click()
        await expect(page.get_by_role("heading", name="Текущая сборка на 2026-06-30")).to_be_visible()
        assert len(await batches()) == 4

        for path in ("/prepare", "/help/upload", "/configure"):
            await page.goto(base + path)
            await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            nav = page.get_by_role("navigation", name="Рабочая область")
            assert abs(await nav.locator("..").evaluate("el => el.getBoundingClientRect().top")) < 1
            await nav.get_by_role("link", name="Анализ данных").click()
            await expect(page).to_have_url(base + "/")
        for width in (390, 1280):
            await page.set_viewport_size({"width": width, "height": 760})
            positions = []
            for path, label in (("/", "Загрузка данных"), ("/prepare", "Анализ данных")):
                await page.goto(base + path)
                nav = page.get_by_role("navigation", name="Рабочая область")
                await expect(nav.get_by_role("link")).to_have_count(1)
                rect = await nav.get_by_role("link", name=label).bounding_box()
                positions.append((rect["x"], rect["y"], rect["width"]))
            assert all(abs(a - b) < 1 for a, b in zip(*positions)), positions
        await browser.close()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        serve(int(sys.argv[1]))
    else:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        server = subprocess.Popen([sys.executable, __file__, str(port)])
        try:
            asyncio.run(verify(f"http://127.0.0.1:{port}"))
        finally:
            server.terminate()
            server.wait(timeout=10)
