from pathlib import Path

from streamlit.testing.v1 import AppTest

from compute_passport import demo_report, enterprise_contract


def test_evidence_inspector_keeps_each_verdict_for_the_same_event(tmp_path, monkeypatch):
    monkeypatch.setenv("CP_DB_PATH", str(tmp_path / "passport.sqlite3"))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "disabled")
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    app.radio(key="navigation").set_value("Evidence Explorer").run()
    app.selectbox(key="evidence-ledger").set_value("operations").run()

    record = app.selectbox(key="evidence-record")
    assert not app.exception
    assert set(record.options) == {
        "o-evaluation · recovered", "o-evaluation · evidence", "o-sla · credit", "o-sla · evidence",
    }
    assert record.value[1:3] == ("o-evaluation", "recovered")
    decisions = demo_report(enterprise_contract())["decisions"]
    credit_index = next(index for index, decision in enumerate(decisions) if decision["result"] == "credit")
    record.set_value(("operations", "o-sla", "credit", credit_index)).run()
    assert any("Operations and buyer attest to the contractual SLA breach" in item.value for item in app.markdown)

    app.selectbox(key="evidence-ledger").set_value("All").run()
    assert app.selectbox(key="evidence-record").value[1:3] == ("o-sla", "credit")
    app.selectbox(key="evidence-ledger").set_value("provider").run()
    assert app.selectbox(key="evidence-record").value[1:3] == ("p-inference-copy", "rejected")
    assert not app.exception
