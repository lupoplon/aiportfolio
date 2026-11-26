from fastapi.testclient import TestClient
from portfolio.web import create_app


def test_monitor_opens_exact_view_and_chart_selection_after_restart(app):
    with TestClient(create_app(app)) as client:
        sid = client.post("/api/sessions").json()["id"]
        plan = {
            "view": "calendar",
            "metrics": ["portfolio_principal_balance", "dpd30_balance_rate"],
            "period_from": "2026-03-01",
            "period_to": "2026-06-01",
            "groups": [{"field": "channel"}],
        }
        assert (
            client.post("/api/analyze", json={"session_id": sid, "plan": plan}).status_code == 200
        )
        result = client.post(
            "/api/actions",
            json={
                "session_id": sid,
                "request": {
                    "kind": "monitor",
                    "action": "save",
                    "name": "Мой вид",
                    "chart_metrics": ["portfolio_principal_balance"],
                },
            },
        )
        assert result.status_code == 200, result.text
        assert result.json()["kind"] != "error", result.text
    from portfolio.service import Application
    from portfolio.data import Repository
    from portfolio.config import Catalog

    restarted = Application(Repository(app.repo.path, Catalog()), app.provider)
    try:
        with TestClient(create_app(restarted)) as client:
            sid = client.post("/api/sessions").json()["id"]
            opened = client.post(
                "/api/actions",
                json={
                    "session_id": sid,
                    "request": {"kind": "monitor", "action": "open", "name": "Мой вид"},
                },
            ).json()
            assert opened["kind"] == "analysis", opened
            saved = client.get("/api/sessions/" + sid).json()["plan"]
            for key, value in plan.items():
                if key == "groups":
                    assert saved[key][0]["field"] == "channel"
                else:
                    assert saved[key] == value
            assert opened["chart_metrics"] == ["portfolio_principal_balance"]
            assert restarted.repo.get("monitor", "Мой вид")["value"]["plan"]["period_from"] is None
    finally:
        restarted.checkpoint_conn.close()
        restarted.repo.db.close()
