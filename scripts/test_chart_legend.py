"""Browser checks for the legend in the existing analysis workspace."""

import asyncio
import json
import os

from playwright.async_api import async_playwright, expect


async def open_chart(page, base, metrics, groups, view="vintage", unavailable_metric=None):
    session = await page.request.post(base + "/api/sessions")
    sid = (await session.json())["id"]
    response = await page.request.post(
        base + "/api/analyze",
        data={
            "session_id": sid,
            "plan": {
                "view": view,
                "metrics": metrics,
                "groups": groups,
                "period_from": "2026-01-01",
                "period_to": "2026-03-01",
            },
        },
    )
    assert response.ok, await response.text()
    await page.add_init_script(
        f'localStorage.setItem("portfolio_session",{json.dumps(sid)});'
        f'localStorage.setItem("portfolio_chart:{sid}:{view}",'
        f'JSON.stringify({{metrics:{json.dumps(metrics)},updatedAt:Date.now()}}));'
    )
    if unavailable_metric:
        async def with_unavailable_metric(route):
            # Keep real analysis and session data. Exercise the UI contract for
            # one metric without observations across the entire selection.
            response = await route.fetch()
            payload = await response.json()
            for row in payload["analysis"]["rows"]:
                row[unavailable_metric] = None
                row["_evidence"][unavailable_metric] = {
                    "status": "MISSING_OBSERVATION",
                    "sample": row["_evidence"][unavailable_metric]["sample"],
                }
            await route.fulfill(response=response, json=payload)

        await page.route(base + "/api/sessions/" + sid, with_unavailable_metric)
    await page.goto(base)
    await expect(page.locator("#chart svg")).to_be_visible()



async def verify_legend(page, base, metrics, groups, view, mark):
    await open_chart(page, base, metrics, groups, view)
    legend = page.get_by_role("region", name="Легенда графика")
    entries = legend.get_by_role("button")
    segment_count = 3 if groups else 1
    await expect(entries).to_have_count(len(metrics) * segment_count)
    await expect(legend.locator(mark)).to_have_count(len(metrics) * segment_count)
    table = legend.get_by_role("table")
    matrix = len(metrics) > 1 and segment_count > 1
    await expect(table).to_have_count(int(matrix))
    if matrix:
        await expect(table.get_by_role("columnheader")).to_have_text(
            ["Метрика", "direct", "noisy", "partner"]
        )
        await expect(table.get_by_role("rowheader")).to_have_count(len(metrics))
        assert await entries.first.inner_text() == ""
        await page.set_viewport_size({"width": 520, "height": 850})
        assert await table.evaluate(
            "(table) => table.parentElement.scrollWidth > table.parentElement.clientWidth"
        )
        await page.set_viewport_size({"width": 1440, "height": 960})
    elif segment_count > 1:
        await expect(entries).to_have_text(["direct", "noisy", "partner"])
    else:
        for label in await entries.all_text_contents():
            assert "%" in label or "₽" in label or "шт." in label, label

    if len(metrics) * segment_count > 1:
        first, second = entries.nth(0), entries.nth(1)
        plots = page.locator("#chart .chart-series")
        await expect(plots).to_have_count(len(metrics) * segment_count)
        swatch = first.locator(mark)
        paint = "stroke" if mark == ".legend-line" else "fill"
        shape = "line" if mark == ".legend-line" else "rect"
        color = await swatch.evaluate("(node) => getComputedStyle(node).backgroundColor")
        await expect(plots.first.locator(shape).first).to_have_css(paint, color)
        await first.focus()
        await expect(plots.nth(0)).to_have_css("opacity", "1")
        await expect(plots.nth(1)).to_have_css("opacity", "0.16")
        await second.hover()
        await expect(plots.nth(0)).to_have_css("opacity", "0.16")
        await expect(plots.nth(1)).to_have_css("opacity", "1")
        await page.mouse.move(0, 0)
        await expect(plots.nth(0)).to_have_css("opacity", "1")
        await expect(plots.nth(1)).to_have_css("opacity", "0.16")
        await page.keyboard.press("Tab")
        await expect(second).to_be_focused()
        await expect(plots.nth(0)).to_have_css("opacity", "0.16")
        await second.evaluate("button => button.blur()")
        await expect(plots.nth(0)).to_have_css("opacity", "1")

async def main():
    base = os.getenv("PORTFOLIO_UI_URL", "http://127.0.0.1:8766").rstrip("/")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]
        )
        for view, metrics, mark, tooltip_metric in [
            (
                "vintage",
                ["npl30_2mob", "npl30_3mob", "npl30_4mob"],
                ".legend-line",
                "NPL30+@2",
            ),
            (
                "calendar",
                ["portfolio_principal_balance", "active_loan_count", "dpd30_principal_balance"],
                ".legend-bar",
                "Остаток основного долга",
            ),
        ]:
            for count in (1, 3):
                for groups in ([], [{"field": "channel"}]):
                    page = await browser.new_page(viewport={"width": 1440, "height": 960})
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    await verify_legend(page, base, metrics[:count], groups, view, mark)
                    point = page.locator("#chart svg > rect[fill=transparent]").first
                    await point.hover()
                    await expect(page.get_by_role("tooltip")).to_contain_text(tooltip_metric)
                    assert not errors, errors
                    await page.close()
        page = await browser.new_page()
        await open_chart(page, base, ["issued_amount"], [{"field": "product"}])
        legend = page.get_by_role("region", name="Легенда графика")
        await expect(legend.get_by_role("button")).to_contain_text("cash")
        await page.close()
        page = await browser.new_page()
        await open_chart(
            page,
            base,
            ["npl30_4mob", "npl30_6mob"],
            [{"field": "channel"}],
            unavailable_metric="npl30_6mob",
        )
        table = page.get_by_role("region", name="Легенда графика").get_by_role("table")
        unavailable = table.get_by_role("row").filter(has_text="NPL30+@6")
        await expect(unavailable.get_by_role("cell")).to_have_text(["—", "—", "—"])
        await expect(table.get_by_role("button")).to_have_count(3)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
