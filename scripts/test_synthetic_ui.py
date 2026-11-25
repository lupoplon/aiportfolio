"""Local browser regression against a disposable empty server; no LLM calls.

Run: .venv/bin/python scripts/test_synthetic_ui.py [http://127.0.0.1:18766]
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:18766"
ROOT = Path(__file__).resolve().parents[1]

with sync_playwright() as p:
    browser = p.chromium.launch(
        executable_path="/usr/bin/google-chrome",
        headless=True,
        args=["--no-sandbox", "--disable-dev-shm-usage"],
    )
    try:
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.set_default_timeout(30000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(BASE)
        page.locator("#sessions option").first.wait_for(state="attached")
        assert page.locator("#emptyState").is_visible()
        sid = page.locator("#sessions").input_value()
        assert page.request.get(BASE + "/api/sessions/" + sid + "/inspect").json()["traces"] == []
        assert page.request.get(BASE + "/api/status").json()["data"] == {}

        page.goto(BASE + "/help/upload")
        page.locator("#schema table").last.wait_for()
        assert page.locator("#schema table").count() == 3
        assert "DECISION" in page.locator("#schema").inner_text()
        assert page.request.get(BASE + "/api/demo-data/portfolio-updates-2026.zip").status == 200
        page.goto(BASE)
        page.locator("#sessions option").first.wait_for(state="attached")
        with page.expect_response(lambda r: r.url.endswith("/api/upload") and r.status == 200):
            page.locator("#upload").set_input_files(
                str(ROOT / "data/local/portfolio-2026-06-30.zip")
            )
        page.locator("#table tbody tr").first.wait_for()

        def update_plan(**changes):
            state = page.request.get(BASE + "/api/sessions/" + sid).json()
            plan = state["plan"] | changes
            response = page.request.post(
                BASE + "/api/analyze", data={"session_id": sid, "plan": plan}
            )
            assert response.status == 200, response.text()

        def action(body):
            response = page.request.post(
                BASE + "/api/actions", data={"session_id": sid, "request": body}
            )
            assert response.status == 200, response.text()
            value = response.json()
            assert value["kind"] != "error", value
            return value

        update_plan(
            view="calendar",
            metrics=["dpd30_balance_rate"],
            filters=[
                {"field": "partner_id", "op": "eq", "value": "P1"},
                {"field": "score", "op": "lt", "value": 550},
                {"field": "origination_date", "op": "lte", "value": "2026-02-28"},
            ],
        )
        page.reload()
        page.locator("#table tbody tr").first.wait_for()
        page.locator("#monitorName").fill("Monthly UI")
        with page.expect_response(lambda r: r.url.endswith("/api/actions")):
            page.locator("#saveMonitor").click()
        card = page.locator(".monitor-card")
        card.get_by_text("Ожидаются новые данные", exact=False).wait_for()
        assert "Что изменилось" not in card.inner_text()

        update_plan(
            view="vintage",
            metrics=["npl30_4mob"],
            filters=[],
            period_from="2026-02-01",
            period_to=None,
            mature_only=True,
        )
        draft = action(
            {
                "kind": "monitor_rule",
                "action": "draft",
                "name": "NPL UI",
                "predicate": [
                    {"field": "partner_id", "op": "eq", "value": "P1"},
                    {"field": "score", "op": "lt", "value": 550},
                ],
            }
        )["data"]
        action({"kind": "monitor_rule", "action": "activate", "monitor_id": draft["monitor_id"]})
        page.reload()
        page.locator("#table tbody tr").first.wait_for()
        for i, date in enumerate(["2026-07-31", "2026-08-31", "2026-09-30"]):
            with page.expect_response(lambda r: r.url.endswith("/api/upload") and r.status == 200):
                page.locator("#upload").set_input_files(
                    str(ROOT / "data/local" / ("portfolio-" + date + ".zip"))
                )
            page.locator(".monitor-card").get_by_text(
                "Данные на 2026-06-30 → " + date, exact=False
            ).wait_for(state="attached")
            comparison = page.request.get(BASE + "/api/monitors").json()[0]["comparison"]
            assert comparison["status"] == "NEW_PERIOD"
            assert all(r["before_period"] != r["after_period"] for r in comparison["rows"])
            feed = page.request.get(BASE + "/api/alerts").json()
            assert len(feed["alerts"]) == [0, 1, 2][i]
            page.locator(".monitor-card summary").get_by_text("Что изменилось", exact=False).click()
            assert "Период было" in page.locator(".monitor-card").inner_text()
        # Same archive: no duplicate evaluation, no new alert.
        with page.expect_response(lambda r: r.url.endswith("/api/upload") and r.status == 200):
            page.locator("#upload").set_input_files(
                str(ROOT / "data/local/portfolio-2026-09-30.zip")
            )
        assert len(page.request.get(BASE + "/api/alerts").json()["alerts"]) == 2
        page.wait_for_function(
            "document.querySelectorAll('#alertCards [data-alert-id]').length===2"
        )
        page.locator("#notification").get_by_text(
            "Данные загружены, мониторинги пересчитаны.", exact=True
        ).wait_for()
        with page.expect_response(lambda r: r.url.endswith("/api/actions") and r.status == 200):
            page.locator("#refreshSnapshot").click()
        page.wait_for_function(
            '!document.getElementById("resultMeta").textContent.includes("Есть новая выгрузка")'
        )
        state = page.request.get(BASE + "/api/sessions/" + sid).json()
        latest = page.request.get(BASE + "/api/status").json()["data"]["snapshot_id"]
        assert state["snapshot_id"] == latest
        assert errors == [], errors
        output = ROOT / "output/verification"
        output.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(output / "synthetic-monitor-updates.png"), full_page=True)
        print(
            "Empty startup, help/downloads, four imports, waiting state, dated comparisons, breach/recovery and duplicate replay: passed."
        )
    finally:
        browser.close()
