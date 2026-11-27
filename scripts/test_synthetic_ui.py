"""Browser regression for the current three-source preparation and monitoring path."""

import asyncio
import socket
import subprocess
import sys

from playwright.async_api import async_playwright, expect
from test_upload_first_file_ui import serve, unified_sources


async def verify(base):
    titles = {"applications": "Заявки и выдачи", "monthly": "Срезы портфеля", "overdue": "Просрочки"}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path="/usr/bin/google-chrome", args=["--no-sandbox"],
        )
        context = await browser.new_context()
        page = await context.new_page()
        for _ in range(40):
            try:
                await page.goto(base + "/prepare", timeout=1000)
                break
            except Exception:
                await asyncio.sleep(.2)
        else:
            raise RuntimeError("Fixture server did not start")

        async def upload(kind, content):
            title = titles[kind]
            await page.get_by_label("Загрузить " + title).set_input_files({
                "name": kind + ".csv", "mimeType": "text/csv", "buffer": content,
            })
            await expect(page.get_by_role("status")).to_contain_text(title + ": файл сохранён")

        async def publish(coverage):
            await page.get_by_role("button", name="Собрать витрину").click()
            await expect(page.get_by_role("status")).to_contain_text("Витрина собрана")
            await page.get_by_role("button", name="Передать в анализ и обновить мониторинги").click()
            await expect(page.get_by_role("status")).to_contain_text(coverage)
            await expect(page.get_by_role("status")).to_contain_text("Мониторинги обновлены")

        await page.goto(base + "/help/upload")
        await expect(page.get_by_role("heading", name="Периоды просрочки")).to_be_visible()
        await page.goto(base + "/prepare")
        files = unified_sources()
        for kind in titles:
            await upload(kind, files[kind])
        await publish("2026-01-31")

        await page.get_by_role("button", name="Передать в анализ и обновить мониторинги").click()
        await expect(page.get_by_role("status")).to_contain_text("уже в анализе")
        await page.get_by_role("link", name="Анализ данных").click()
        await expect(page).to_have_url(base + "/")
        await expect(page.locator("#table tbody tr").first).to_be_visible()
        sid = await page.locator("#sessions").input_value()
        selected = await page.request.post(base + "/api/analyze", data={
            "session_id": sid, "plan": {"view": "calendar", "metrics": ["dpd30_balance_rate"]},
        })
        assert selected.ok, await selected.text()
        await page.reload()
        await expect(page.locator("#table tbody tr").first).to_be_visible()
        await page.locator("#monitorName").fill("Январская база")
        await page.get_by_role("button", name="Сохранить вид и создать мониторинг").click()
        await expect(page.locator(".monitor-card")).to_contain_text("Ожидаются новые данные")

        workspace = page
        page = await workspace.context.new_page()
        await page.goto(base + "/prepare")
        await upload("monthly", files["monthly"] +
                     b"L1,2026-02-28,900,active,90\nL2,2026-02-28,1800,active,50\n")
        await publish("2026-02-28")
        await page.close()
        page = workspace
        await page.bring_to_front()
        await page.evaluate("window.dispatchEvent(new Event('focus'))")
        await expect(page.locator("#resultMeta")).to_contain_text("2026-01-31")
        await expect(page.locator("#resultMeta")).to_contain_text("Новые данные на 2026-02-28")
        await page.get_by_role("button", name="Пересчитать на новых данных").click()
        await expect(page.locator("#resultMeta")).to_have_text("Расчёт по данным на 2026-02-28")
        await page.reload()
        compare = page.locator(".monitor-card").get_by_text("Что изменилось с постановки")
        await compare.click()
        await expect(page.locator(".monitor-card")).to_contain_text("33,33%")
        await expect(page.locator(".monitor-card")).to_contain_text("100%")
        await browser.close()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        serve(int(sys.argv[1]))
    else:
        with socket.socket() as socket_for_port:
            socket_for_port.bind(("127.0.0.1", 0))
            port = socket_for_port.getsockname()[1]
        server = subprocess.Popen([sys.executable, __file__, str(port)])
        try:
            asyncio.run(verify(f"http://127.0.0.1:{port}"))
        finally:
            server.terminate()
            server.wait(timeout=10)
