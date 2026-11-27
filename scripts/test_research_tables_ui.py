"""Browser regression for grouped tables and applying a pair to the current analysis."""

import asyncio
import json
import os

from playwright.async_api import async_playwright, expect


async def main():
    base = os.getenv("PORTFOLIO_UI_URL", "http://127.0.0.1:8766").rstrip("/")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]
        )
        page = await browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        sid = (await (await page.request.post(base + "/api/sessions")).json())["id"]
        long_label = "W" * 26
        initial = {
            "view": "vintage",
            "metrics": ["issued_amount", "issued_loan_count"],
            "filters": [{"field": "product", "op": "eq", "value": "cash"}],
            "period_from": "2026-01-01",
            "period_to": "2026-03-01",
            "groups": [
                {
                    "field": "score",
                    "kind": "bands",
                    "bands": [{"label": long_label, "lower": 500, "upper": 600}],
                }
            ],
        }
        baseline = await page.request.post(
            base + "/api/analyze", data={"session_id": sid, "plan": initial}
        )
        assert baseline.ok, await baseline.text()
        snapshot = (await baseline.json())["analysis"]["snapshot_id"]
        charts = {"metrics": initial["metrics"]}
        await page.add_init_script(
            f'localStorage.setItem("portfolio_session",{json.dumps(sid)});'
            f'localStorage.setItem("portfolio_chart:{sid}:segments",JSON.stringify({{...{json.dumps(charts)},updatedAt:Date.now()}}));'
        )
        await page.goto(base)
        tabs = page.get_by_role("tablist", name="Инструменты анализа")
        await expect(tabs).to_be_visible()
        await tabs.get_by_role("tab", name="Атрибуты", exact=True).click()
        await page.locator("#attributesMetric").select_option("issued_amount")
        await page.get_by_role("button", name="Показать атрибуты").click()
        await expect(page.locator("#tool-attributes .research-card")).to_have_count(await page.locator("#attributesFields input:checked").count())
        await expect(page.locator("#tool-attributes table")).to_have_count(0)
        await expect(page.locator("#tool-attributes .research-visual-value").first).to_contain_text("шт.")
        await tabs.get_by_role("tab", name="Пары", exact=True).click()
        await page.locator("#pairFirst").select_option("channel")
        await page.locator("#pairSecond").select_option("score")
        await page.locator("#pairsMetric").select_option("issued_amount")
        await page.get_by_role("button", name="Показать пары").click()
        pair = page.locator('#tool-pairs .research-heatmap tbody button[data-research-label$="' + long_label + '"]').first
        await expect(pair).to_be_visible()
        async with page.expect_response(
            lambda res: res.url.endswith("/api/analyze") and res.request.method == "POST"
        ) as result:
            await pair.click()
        response = await result.value
        assert response.ok, await response.text()
        accepted = await response.json()
        filters = accepted["plan"]["filters"]
        assert initial["filters"][0] in filters
        assert {condition["op"] for condition in filters if condition["field"] == "score"} == {
            "gte",
            "lt",
        }
        assert any(
            condition["field"] == "channel" and condition["op"] == "eq" for condition in filters
        )
        assert accepted["plan"]["period_from"] == initial["period_from"]
        assert accepted["plan"]["period_to"] == initial["period_to"]
        assert accepted["analysis"]["snapshot_id"] == snapshot
        await expect(page.locator("#tool-pairs .tool-results")).not_to_have_attribute("aria-busy", "true")
        await expect(page.locator("#tool-pairs .research-heatmap")).to_be_visible()

        await page.locator("[data-view=segments]").click()
        await expect(page.locator("#table th").first).to_have_text("Сегмент")
        await expect(page.locator("#table th", has_text="₽")).to_be_visible()
        segment = page.locator("#chart [data-segment-label]")
        await expect(segment).to_have_text(long_label)
        assert await segment.evaluate(
            "(box) => box.firstChild.scrollHeight <= Number(box.getAttribute('height'))"
        )
        await expect(page.locator("#chart rect[data-metric]")).to_have_count(2)
        await expect(page.locator("#legend span.dot")).to_have_count(2)
        assert not errors, errors
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
