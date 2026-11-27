"""Run the browser acceptance of Stage B and forecast on an isolated portfolio."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1] / "tests"
sys.path.insert(0, str(TESTS))

from playwright.async_api import async_playwright, expect

from test_chart_legend import open_chart
from test_forecast_and_research import portfolio


def serve(port):
    import uvicorn

    from eda_agent.offline_planner import ScriptedPlanner
    from portfolio.config import Catalog
    from portfolio.data import Repository
    from portfolio.service import Application
    from portfolio.vintage_forecast import train
    from portfolio.web import create_app

    with tempfile.TemporaryDirectory() as work:
        app = Application(Repository(Path(work) / "test.sqlite", Catalog()), ScriptedPlanner())
        snapshot = app.upload(portfolio("2026-08-31", unique_regions=True), replace=True)["snapshot_id"]
        model = Path(work) / "model.json"
        model.write_text(json.dumps(train(app.archive.engine(snapshot), snapshot)))
        os.environ["PORTFOLIO_FORECAST_MODEL"] = str(model)
        os.environ["EDA_MVP_ENABLED"] = "1"
        uvicorn.run(create_app(app), host="127.0.0.1", port=port, log_level="error")


async def verify(base):
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path="/usr/bin/google-chrome", args=["--no-sandbox"]
        )
        page = await browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for _ in range(40):
            try:
                if (await page.request.get(base + "/api/status", timeout=1000)).ok:
                    break
            except Exception:
                await asyncio.sleep(.25)
        else:
            raise RuntimeError("Fixture server did not start")
        await open_chart(page, base, ["active_loan_count", "dpd30_balance_rate"],
                         [{"field": "channel", "kind": "category"}], view="calendar")
        sid = await page.evaluate('localStorage.getItem("portfolio_session")')
        original = (await (await page.request.get(base + "/api/sessions/" + sid)).json())["plan"]
        async with page.expect_response(lambda response: response.url.endswith("/api/analyze")):
            await page.get_by_role("button", name="Анализ заявок", exact=True).click()
        await expect(page.locator("#applicationScope")).to_be_visible()
        async with page.expect_response(lambda response: response.url.endswith("/api/analyze")):
            await page.locator("#applicationDecision").select_option("0")
        async with page.expect_response(lambda response: response.url.endswith("/api/analyze")) as reply:
            await page.get_by_role("button", name="Закрыть анализ заявок").click(timeout=3000)
        restored = await (await reply.value).json()
        assert restored["plan"] == original
        await expect(page.locator("#applicationScope")).to_be_hidden()
        await expect(page.locator("#calendarButton")).to_have_class("active")
        await expect(page.locator("#chart svg")).to_be_visible()
        await open_chart(page, base, ["npl30_4mob_account_rate", "npl30_4mob_account_forecast"], [])
        await page.get_by_role("button", name="Свои группы…").click()
        await page.locator("#groupField").select_option("score")
        await expect(page.locator("#bucketPreset")).to_have_value("10")
        await expect(page.locator("#bucketOrigin")).to_have_value("550")
        step = float(await page.locator("#bucketWidth").input_value())
        assert 15 < step < 20
        await page.locator("#bucketPreset").select_option("5")
        assert float(await page.locator("#bucketWidth").input_value()) > step
        await page.locator("#groupField").select_option("origination_date")
        await page.get_by_label("С месяца выдачи", exact=True).first.select_option("2026-01")
        await page.get_by_label("По месяц выдачи включительно", exact=True).first.select_option("2026-02")
        await expect(page.get_by_label("От (включая)", exact=True).first).to_have_value("2026-01-01")
        upper = page.get_by_label("До (не включая)", exact=True).first
        await expect(upper).to_have_value("2026-03-01")
        await upper.fill("2026-02-15")
        await expect(page.get_by_label("По месяц выдачи включительно", exact=True).first).to_have_value("")
        await page.get_by_label("По месяц выдачи включительно", exact=True).first.select_option("2026-02")
        async with page.expect_response(lambda response: response.url.endswith("/api/analyze")) as reply:
            await page.get_by_role("button", name="Добавить разрез").click()
        grouped = await (await reply.value).json()
        band = grouped["plan"]["groups"][0]["bands"][0]
        assert (band["lower"], band["upper"]) == ("2026-01-01", "2026-03-01")
        await open_chart(page, base, ["npl30_4mob_account_rate", "npl30_4mob_account_forecast"], [])
        await page.locator('#chart [data-chart-period="2026-01-01"]').first.hover()
        await expect(page.get_by_role("tooltip")).to_contain_text("Винтаж · 2026 · январь")
        async def first_row_count():
            return await page.locator("#groupChoices").evaluate(
                """el => {
                    const boxes = [...el.children].filter(node => !node.hidden)
                        .map(node => node.getBoundingClientRect());
                    return boxes.filter(box => Math.abs(box.top - boxes[0].top) < 1).length;
                }"""
            )

        await page.set_viewport_size({"width": 390, "height": 760})
        await expect(page.locator("#moreGroups")).to_have_count(0)
        narrow = await first_row_count()
        total = await page.locator("#groupChoices .quick-group").count()
        await expect(page.locator("#groupChoices .quick-group:visible")).to_have_count(total)
        await page.set_viewport_size({"width": 1320, "height": 860})
        assert await first_row_count() > narrow

        names = [
            "NPL30+@2 доля суммы %", "NPL30+@2 сумма",
            "NPL30+@2 кол-во", "NPL30+@2 доля кол-ва %",
        ]
        group = page.locator("#metrics fieldset").filter(has=page.get_by_text("NPL30+@2", exact=True))
        await expect(group.locator("label")).to_have_text(names)
        for selector in ("#attributesMetric", "#pairsMetric"):
            options = page.locator(selector + ' optgroup[label="NPL30+@2"] option')
            await expect(options).to_have_text(names)
        config = await browser.new_page()
        await config.goto(base + "/configure")
        for selector in ("#template", "#analyticMetric", "#previewMetric"):
            options = config.locator(selector + ' optgroup[label="NPL30+@2"] option')
            await expect(options).to_have_text(names)
        await config.close()
        tabs = page.get_by_role("tablist", name="Инструменты анализа")
        await tabs.get_by_role("tab", name="Атрибуты", exact=True).click()
        await page.locator("#attributesMetric").select_option("npl30_4mob_account_rate")
        choices = page.locator("#attributesFields input")
        assert await choices.count() > 4
        assert await page.locator("#attributesFields input:checked").count() == await choices.count()
        await page.get_by_role("button", name="Показать атрибуты").click()
        await expect(page.locator("#tool-attributes .research-attribute").first).to_be_visible()
        regions = page.locator("#tool-attributes .research-card").filter(has=page.get_by_role("heading", name="Регион", exact=False))
        await expect(regions).to_contain_text("Группы 1–100 из 120")
        await regions.get_by_role("button", name="Дальше").click()
        await expect(regions).to_contain_text("Группы 101–120 из 120")
        await regions.get_by_role("button", name="Назад").click()
        await expect(regions).to_contain_text("Группы 1–100 из 120")
        await tabs.get_by_role("tab", name="Пары", exact=True).click()
        await page.locator("#pairsMetric").select_option("npl30_4mob_account_rate")
        await page.locator("#pairFirst").select_option("channel")
        await page.locator("#pairSecond").select_option("score")
        await page.get_by_role("button", name="Показать пары").click()
        await expect(page.get_by_role("table", name="Тепловая карта", exact=False)).to_be_visible()
        await expect(page.locator("#tool-pairs .tool-results table")).to_have_count(1)
        await expect(page.locator("#pairRanking table")).to_be_visible()
        await page.locator("#pairRanking tbody button").first.click()
        await expect(page.locator("#pairsResult .research-heatmap")).to_be_visible()
        await tabs.get_by_role("tab", name="Дерево", exact=True).click()
        await page.locator("#riskTreeForm input[name=minimum]").fill("20")
        await page.get_by_role("button", name="Построить дерево").click()
        await expect(page.locator("#tool-tree .risk-tree-node").nth(1)).to_be_visible()
        await tabs.get_by_role("tab", name="Ранний риск", exact=True).click()
        await page.locator("#periodTo").select_option("2026-07")
        await page.locator("#earlyMin").fill("100")
        await page.get_by_role("button", name="Проверить прогноз").click()
        await expect(page.locator("#tool-early")).to_contain_text("Выше порога")
        await page.get_by_role("button", name="Открыть винтаж").click()
        await expect(page.locator("#table")).to_contain_text("Прогноз на 2026-08-31")
        await tabs.get_by_role("tab", name="Ранний риск", exact=True).click()
        await page.get_by_role("button", name="Ранее сохранённые прогнозы").click()
        await page.get_by_role("button", name="Сверить с фактом").click()
        await expect(page.locator("#tool-early")).to_contain_text("не достигли четвёртого месяца")
        refresh_page = await browser.new_page()
        refresh_page.on("pageerror", lambda error: errors.append(str(error)))
        await verify_research_refresh(refresh_page, base, refresh_page.get_by_role("tablist", name="Инструменты анализа"))
        calendar = await browser.new_page()
        await open_chart(calendar, base, ["dpd30_balance_rate"], [], view="calendar")
        await calendar.locator('#chart [data-chart-period="2026-01-01"]').first.hover()
        await expect(calendar.get_by_role("tooltip")).to_contain_text("Срез · 2026 · январь")
        assert not errors, errors
        await browser.close()


async def verify_research_refresh(page, base, tabs):
    await open_chart(page, base, ["npl30_4mob_account_rate"], [])
    await tabs.get_by_role("tab", name="Атрибуты", exact=True).click()
    scope = page.locator("#tool-attributes")
    checks = scope.locator('fieldset input[type=checkbox]')
    for checkbox in await checks.all():
        if await checkbox.get_attribute("value") != "channel":
            await checkbox.uncheck()
    await scope.locator('input[value="channel"]').check()
    await page.get_by_role("button", name="Показать атрибуты").click()
    action = scope.locator('.research-visual-value[data-research-label="direct"]')
    await expect(action).to_be_visible()
    await action.hover()
    await expect(page.get_by_role("tooltip")).to_contain_text("Сумма выдач")
    arrived, release = asyncio.Event(), asyncio.Event()

    async def delay_refresh(route):
        arrived.set()
        await release.wait()
        await route.continue_()

    await page.route("**/api/analysis-tools/run", delay_refresh)
    await action.click()
    await asyncio.wait_for(arrived.wait(), timeout=10)
    try:
        await expect(scope.locator(".tool-results")).to_have_attribute("aria-busy", "true")
        await expect(scope.locator(".research-visual")).to_be_visible()
    finally:
        release.set()
    await expect(scope.locator(".tool-results")).not_to_have_attribute("aria-busy", "true")
    await page.unroute("**/api/analysis-tools/run")
    await expect(scope.locator(".research-visual-value")).to_have_count(1)
    await expect(scope.locator("table")).to_have_count(0)
    assert await scope.locator(".research-visual").evaluate("el => getComputedStyle(el).maxHeight") == "none"

    await tabs.get_by_role("tab", name="Пары", exact=True).click()
    await page.locator("#pairFirst").select_option("channel")
    await page.locator("#pairSecond").select_option("score")
    await page.get_by_role("button", name="Показать пары").click()
    pair = page.locator("#tool-pairs .research-heatmap")
    await expect(pair).to_be_visible()
    await pair.locator("tbody button").first.hover()
    await expect(page.get_by_role("tooltip")).to_contain_text("оба условия")
    async with page.expect_response(
        lambda response: response.url.endswith("/api/analysis-tools/run")
    ):
        await pair.locator("tbody button").first.click()
    await expect(page.locator("#tool-pairs .tool-results")).not_to_have_attribute("aria-busy", "true")
    await expect(pair).to_be_visible()

    await open_chart(page, base, ["npl30_4mob_account_rate"], [])
    await tabs.get_by_role("tab", name="Дерево", exact=True).click()
    await page.locator("#riskTreeForm input[name=minimum]").fill("20")
    await page.get_by_role("button", name="Построить дерево").click()
    tree = page.locator("#tool-tree")
    branch = tree.locator(".risk-tree-node").nth(1)
    await expect(branch).to_be_visible()
    await branch.hover()
    await expect(page.get_by_role("tooltip")).to_contain_text("С просрочкой")
    async with page.expect_response(
        lambda response: response.url.endswith("/api/analysis-tools/run")
    ):
        await branch.click()
    await expect(tree.locator(".tool-results")).not_to_have_attribute("aria-busy", "true")
    await expect(tree.locator(".risk-tree")).to_be_visible()
    await expect(tree).not_to_contain_text("Отбор изменился")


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
