"""The dashboard in the repository must only query metrics that the service really has,
and must show every metric the service defines."""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import Any

from prometheus_client import REGISTRY
from prometheus_client.metrics_core import Metric

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "monitoring" / "grafana" / "dashboards" / "ledger.json"
DATASOURCE = ROOT / "monitoring" / "grafana" / "provisioning" / "datasources" / "prometheus.yml"


def sample_names(metric: Metric) -> set[str]:
    """The sample names a query can use for this metric family."""
    if metric.type == "counter":
        return {f"{metric.name}_total"}
    if metric.type == "histogram":
        return {f"{metric.name}_{suffix}" for suffix in ("bucket", "count", "sum")}
    return {metric.name}


def service_metrics() -> list[Metric]:
    importlib.import_module("ledger.metrics")  # defining the metrics registers them
    return [metric for metric in REGISTRY.collect() if metric.name.startswith("ledger_")]


def dashboard() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    return loaded


def panels() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = dashboard()["panels"]
    return found


def used_metric_names() -> set[str]:
    names: set[str] = set()
    for panel in panels():
        targets: list[dict[str, Any]] = panel["targets"]
        for target in targets:
            expression: str = target["expr"]
            names.update(re.findall(r"\bledger_[a-z0-9_]+", expression))
    return names


def test_every_query_uses_an_existing_metric() -> None:
    known: set[str] = set()
    for metric in service_metrics():
        known |= sample_names(metric)

    used = used_metric_names()

    assert used
    assert used <= known, sorted(used - known)


def test_every_metric_of_the_service_is_on_the_dashboard() -> None:
    used = used_metric_names()

    missing = [m.name for m in service_metrics() if not sample_names(m) & used]

    assert missing == []


def test_panels_use_the_provisioned_datasource_and_have_unique_ids() -> None:
    ids: list[int] = [panel["id"] for panel in panels()]

    assert len(ids) == len(set(ids))
    for panel in panels():
        assert panel["datasource"] == {"type": "prometheus", "uid": "prometheus"}
        assert panel["targets"]
    assert dashboard()["uid"] == "ledger-overview"
    assert "uid: prometheus" in DATASOURCE.read_text(encoding="utf-8")
