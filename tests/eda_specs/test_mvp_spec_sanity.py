"""Fast schema/document checks. These are NOT behavior/analytics tests."""
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[2]
CASES = ROOT / "scenarios" / "presentation" / "mvp"
REQUIRED_FILES = {
    "01_existing_basic_analysis.yaml",
    "02_existing_memory_followup.yaml",
    "03_anomaly_discovery.yaml",
    "04_three_month_deterioration.yaml",
    "05_early_warning_immature.yaml",
    "06_partner_diagnostics.yaml",
    "07_static_chat_parity.yaml",
    "08_monitor_fresh_snapshot.yaml",
}

def test_mvp_cases_have_unique_ids_and_real_steps():
    files = list(CASES.glob("*.yaml"))
    assert {p.name for p in files} == REQUIRED_FILES
    docs = [yaml.safe_load(p.read_text(encoding="utf-8")) for p in files]
    assert len({d["id"] for d in docs}) == len(REQUIRED_FILES)
    for doc in docs:
        assert doc["fixture"] == "synthetic_credit_mvp_v1"
        assert doc["snapshot"] in {"S0", "S1", "S2"}
        assert len(doc["steps"]) >= 2
        assert all({"type", "input", "expect"} <= set(step) for step in doc["steps"])
        assert all(isinstance(step["expect"], dict) and step["expect"] for step in doc["steps"])

def test_data_inventory_is_not_falsely_marked_present():
    inventory = yaml.safe_load(
        (ROOT / "config" / "mvp_data_inventory.yaml").read_text(encoding="utf-8")
    )
    assert inventory["fields"]
    assert all(field["status"] == "unknown" for field in inventory["fields"].values())

def test_policy_has_four_comparable_points():
    policy = yaml.safe_load(
        (ROOT / "config" / "mvp_operator_policy.yaml").read_text(encoding="utf-8")
    )
    trend = policy["consecutive_deterioration"]
    assert trend["required_comparable_points"] == trend["worsening_transitions"] + 1
