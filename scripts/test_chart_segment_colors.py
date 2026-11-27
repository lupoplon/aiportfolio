"""Browser regression for shared segment colors in temporal graphs."""

import asyncio
import os

from playwright.async_api import async_playwright, expect

from test_chart_legend import open_chart


async def main():
    base = os.getenv("PORTFOLIO_UI_URL", "http://127.0.0.1:8766").rstrip("/")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]
        )
        page = await browser.new_page()
        await open_chart(
            page, base, ["npl30_4mob", "issued_amount"], [{"field": "channel"}]
        )
        chart = page.locator("#chart")
        direct = chart.locator('.chart-series[aria-label="Сумма выдач · direct"]')
        line = chart.locator('.chart-series[aria-label="NPL30+@4 доля суммы % · direct"] line').first
        bar = direct.locator("rect").first
        await expect(line).to_be_attached()
        color = await line.evaluate("(line) => getComputedStyle(line).stroke")
        await expect(bar).to_have_css("fill", color)

        async def propose_threshold(route):
            request = route.request.post_data_json
            response = await page.request.post(
                base + "/api/actions",
                data={
                    "session_id": request["session_id"],
                    "revision": request["revision"],
                    "description": request["message"],
                    "request": {
                        "kind": "anomaly", "action": "run",
                        "rule": {
                            "metric": "npl30_4mob", "op": "gt",
                            "threshold": 0.4, "min_sample": 1,
                        },
                    },
                },
            )
            await route.fulfill(response=response)

        await page.route(base + "/api/chat", propose_threshold)
        await page.locator("#message").fill("Проверить порог 40% для NPL30+@4")
        await page.locator("#send").click()
        await expect(page.locator("#legend")).to_contain_text("Порог")
        noisy = chart.locator('.chart-series[aria-label="NPL30+@4 доля суммы % · noisy"]')
        await expect(noisy.locator("path").last).to_have_css("fill", "rgb(192, 58, 56)")
        await expect(line).to_have_css("stroke", color)
        await page.close()
        page = await browser.new_page()
        await open_chart(
            page, base,
            ["npl30_4mob", "npl30_6mob", "issued_amount", "issued_loan_count"],
            [{"field": "channel"}, {"field": "product"}],
        )
        legend = page.get_by_role("region", name="Легенда графика")
        await expect(legend.get_by_role("columnheader", name="direct × cash")).to_be_visible()
        chart = page.locator("#chart")
        first = chart.locator('.chart-series[aria-label="NPL30+@4 доля суммы % · direct × cash"]')
        second = chart.locator('.chart-series[aria-label="NPL30+@6 доля суммы % · direct × cash"]')
        other = chart.locator('.chart-series[aria-label="NPL30+@4 доля суммы % · noisy × cash"]')
        line_color = await first.locator("line").first.evaluate("el => getComputedStyle(el).stroke")
        await expect(second.locator("line").first).to_have_css("stroke", line_color)
        assert await other.locator("line").first.evaluate("el => getComputedStyle(el).stroke") != line_color
        first_shape = await first.locator("path").first.get_attribute("d")
        second_shape = await second.locator("path").first.get_attribute("d")
        assert first_shape != second_shape
        entry = legend.get_by_role("button", name="NPL30+@6 доля суммы % · direct × cash")
        await expect(entry.locator("path")).to_have_attribute("d", second_shape)
        await expect(entry.locator("path")).to_have_css("fill", line_color)
        await expect(second.locator('line[stroke-dasharray="5 4"]').first).to_be_attached()

        bars = [chart.locator(f'.chart-series[aria-label="{label} · direct × cash"] rect').first
                for label in ("Сумма выдач", "Количество выдач")]
        fills = [await bar.evaluate("el => getComputedStyle(el).fill") for bar in bars]
        assert fills[0] == line_color and fills[1] != line_color
        await expect(legend.get_by_role("button", name="Количество выдач, шт. · direct × cash")
                     .locator(".legend-bar")).to_have_css("background-color", fills[1])
        await entry.hover()
        await expect(first).to_have_css("opacity", "0.16")
        await page.mouse.move(0, 0)
        await entry.focus()
        await expect(first).to_have_css("opacity", "0.16")
        await chart.locator('svg > rect[fill="transparent"]').first.hover()
        await expect(page.get_by_role("tooltip")).to_contain_text("NPL30+@4")

        await page.get_by_role("button", name="Убрать с графика: NPL30+@4 доля суммы %", exact=True).click()
        await expect(second.locator("line").first).to_have_css("stroke", line_color)
        await page.get_by_role("button", name="Добавить на график: NPL30+@4 доля суммы %", exact=True).click()
        await expect(first.locator("line").first).to_have_css("stroke", line_color)
        await expect(second.locator("line").first).to_have_css("stroke", line_color)
        await page.close()
        page = await browser.new_page()
        await open_chart(
            page, base, ["dpd30_balance_rate", "portfolio_principal_balance"], [], "calendar"
        )
        chart = page.locator("#chart")
        line = chart.locator(".chart-series line").first
        bar = chart.locator(".chart-series rect[data-metric=portfolio_principal_balance]").first
        color = await line.evaluate("el => getComputedStyle(el).stroke")
        await expect(bar).to_have_css("fill", color)
        await page.close()
        page = await browser.new_page()
        await open_chart(
            page,
            base,
            [
                "first_payment_delay", "npl30_2mob", "npl30_3mob", "npl30_4mob",
                "npl90_4mob", "npl30_6mob", "npl90_12mob",
            ],
            [],
        )
        numbered = page.locator("#chart .chart-series").last.locator("text").first
        await expect(numbered).to_have_text("7")
        await expect(page.get_by_role("region", name="Легенда графика").locator("svg text")).to_have_text("7")
        await page.close()
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
