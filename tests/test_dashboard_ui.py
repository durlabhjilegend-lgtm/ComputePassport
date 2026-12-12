import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from compute_passport import demo_report, enterprise_contract
from store import Store


def test_dashboard_defaults_to_rehearsal_and_preserves_the_enterprise_link(tmp_path, monkeypatch):
    db_path = tmp_path / "passports.sqlite3"
    monkeypatch.setenv("CP_DB_PATH", str(db_path))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "disabled")
    enterprise = demo_report(enterprise_contract("enterprise"))
    store = Store(db_path)
    store.save_passport(enterprise)
    store.save_billing(enterprise["passport_id"], {"last_error": "Sandbox export transaction limit"})

    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    assert not app.exception
    assert not app.sidebar.selectbox
    assert [metric.value for metric in app.metric] == ["$24,360 USD", "$1,560", "$1,920"]
    waterfall, donut, impact = [json.loads(chart.proto.spec)["data"][0] for chart in app.get("plotly_chart")]
    assert waterfall["type"] == "waterfall"
    assert donut["type"] == "pie" and donut["values"] == [9600, 800, 400]
    assert impact["type"] == "bar" and impact["x"] == [-1560.0, 1920.0]

    app.query_params["scenario"] = ["enterprise"]
    app.run()
    assert app.metric[0].value == "$30,600 USD"
    app.radio(key="navigation").set_value("Stripe Billing").run()
    rehearsal = next(button for button in app.button if button.label == "Open sandbox payment rehearsal")
    rehearsal.click().run()
    assert app.query_params["scenario"] == "rehearsal"
    assert any(metric.value == "$24,360" for metric in app.metric)
    assert not app.exception
