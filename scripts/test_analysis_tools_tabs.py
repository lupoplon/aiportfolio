"""Exercise analysis tool tabs against scripts/serve_fixture.py."""

import asyncio
import os
from playwright.async_api import async_playwright, expect


async def main():
    base = os.getenv("PORTFOLIO_UI_URL", "http://127.0.0.1:8766").rstrip("/")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]
        )
        page = await browser.new_page()
        await page.goto(base)
        tabs = page.get_by_role("tablist", name="Инструменты анализа")
        await expect(tabs).to_be_visible()
        await tabs.get_by_role("tab", name="Поиск групп").focus()
        await page.keyboard.press("ArrowRight")
        await expect(tabs.get_by_role("tab", name="Атрибуты")).to_have_attribute(
            "aria-selected", "true"
        )
        await page.keyboard.press("Home")
        await expect(page.locator("#discoveryMetric")).to_have_value("npl30_4mob")
        await expect(page.locator("#runDiscovery")).to_be_enabled()
        async with page.expect_request(lambda req: req.url.endswith("/api/actions")) as info:
            await page.locator("#runDiscovery").click()
        assert (await info.value).post_data_json["request"]["metric"] == "npl30_4mob"
        await expect(page.locator("#tool-discovery .tool-results")).to_be_visible()
        await tabs.get_by_role("tab", name="Договоры").click()
        await expect(page.locator("#tool-discovery")).to_be_hidden()
        await page.get_by_role("button", name="Показать договоры").click()
        await expect(page.locator("#tool-contracts .tool-results")).to_contain_text(
            "подходящих договоров"
        )
        await tabs.get_by_role("tab", name="Сохранённые сегменты").click()
        await page.get_by_role("button", name="Показать сохранённые сегменты").click()
        await expect(page.locator("#tool-saved .tool-results")).to_contain_text(
            "Сохранённых сегментов пока нет"
        )
        await expect(page.locator("#monitoring")).to_contain_text("Правила мониторинга")
        await page.set_viewport_size({"width": 390, "height": 844})
        await expect(tabs).to_be_visible()
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
