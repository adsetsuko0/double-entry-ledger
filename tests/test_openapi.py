from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ledger.main import app

COMMITTED = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"


def v1_operations() -> list[tuple[str, str, dict[str, Any]]]:
    schema = app.openapi()
    return [
        (method.upper(), path, operation)
        for path, item in schema["paths"].items()
        if path.startswith("/v1/")
        for method, operation in item.items()
    ]


def test_the_committed_openapi_file_is_current() -> None:
    committed = json.loads(COMMITTED.read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(app.openapi())), (
        "docs/openapi.json is out of date; run: "
        "uv run python -m ledger.cli export-openapi --out docs/openapi.json"
    )


def test_every_v1_operation_documents_401_and_422_in_the_error_format() -> None:
    operations = v1_operations()
    assert operations
    for method, path, operation in operations:
        responses = operation["responses"]
        assert "401" in responses, f"{method} {path} does not document 401"
        schema = responses["422"]["content"]["application/json"]["schema"]
        assert schema["$ref"].endswith("/ErrorResponse"), (
            f"{method} {path}: 422 is not ErrorResponse"
        )


def test_operations_with_an_idempotency_key_document_409() -> None:
    keyed = [
        (method, path, operation)
        for method, path, operation in v1_operations()
        if any(p["name"] == "Idempotency-Key" for p in operation.get("parameters", []))
    ]
    assert len(keyed) == 5  # transfer, reversal, hold, capture, void
    for method, path, operation in keyed:
        assert "409" in operation["responses"], f"{method} {path} does not document 409"
