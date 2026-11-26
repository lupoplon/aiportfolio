"""Run against scripts/serve_fixture.py to check rapid view switching."""

import asyncio
import os

BASE = os.getenv("PORTFOLIO_UI_URL", "http://127.0.0.1:8766").rstrip("/")
from playwright.async_api import async_playwright, expect


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]
        )
        page = await browser.new_page()
        page.set_default_timeout(7000)
        session = await page.request.post(BASE + "/api/sessions")
        sid = (await session.json())["id"]
        response = await page.request.post(
            BASE + "/api/analyze",
            data={
                "session_id": sid,
                "plan": {
                    "view": "vintage",
                    "metrics": [
                        "application_count",
                        "issued_loan_count",
                        "issued_amount",
                        "approval_rate",
                    ],
                },
            },
        )
        assert response.ok, await response.text()
        await page.add_init_script(f'localStorage.setItem("portfolio_session","{sid}")')
        await page.goto(BASE + "/")
        await expect(page.locator("#metricCount")).to_have_text("4")
        entered, release = asyncio.Event(), asyncio.Event()
        requests = []

        async def hold(route):
            requests.append(route.request.post_data_json["plan"])
            if len(requests) == 1:
                entered.set()
                await release.wait()
            await route.continue_()

        await page.route("**/api/analyze", hold)
        await page.locator("#metricMenu summary").click()
        await page.locator("#metrics input[value=application_count]").uncheck()
        await asyncio.wait_for(entered.wait(), 5)
        await page.locator("#closeMetrics").click()
        await page.locator("[data-view=segments]").click()
        await page.locator("[data-view=calendar]").click()
        await page.locator("[data-view=vintage]").click()
        release.set()
        await page.wait_for_function('document.querySelector("#metricCount").textContent==="3"')
        await page.wait_for_function(
            """async sid => {
    const session = await (await fetch('/api/sessions/' + sid)).json();
    return session.plan.view === 'vintage' && session.plan.metrics.length === 3;
  }""",
            arg=sid,
        )
        expected = ["issued_loan_count", "issued_amount", "approval_rate"]
        assert set(requests[-1]["metrics"]) == set(expected), requests[-1]["metrics"]
        assert requests[-1]["view"] == "vintage", requests[-1]["view"]
        await page.reload()
        await expect(page.locator("#metricCount")).to_have_text("3")
        await browser.close()


asyncio.run(main())
