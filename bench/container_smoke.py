from __future__ import annotations

import re
import shutil
import subprocess
import sys
import uuid

import httpx
from sqlalchemy import exc

BASE_URL = "http://localhost:8001"
TIMEOUT = 15.0


def check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)
    print(f"PASS: {message}")


def operator(*args: str) -> str:
    docker = shutil.which("docker")
    if docker is None:
        raise RuntimeError("Docker executable not found in PATH")

    # Arguments are fixed CLI commands plus locally generated numeric IDs.
    result = subprocess.run(  # noqa: S603
        [
            docker,
            "compose",
            "exec",
            "-T",
            "app",
            "python",
            "-m",
            "ledger.cli",
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


def main() -> None:
    client_name = f"container-smoke-{uuid.uuid4().hex[:8]}"
    output = operator("create-client", "--name", client_name)
    match = re.search(r"api key:\s*(lk_\S+)", output)
    check(match is not None, "operator CLI creates an API client and returns its key")
    if match is None:
        raise RuntimeError(f"Could not extract API key from CLI output:\n{output}")
    api_key = match.group(1)

    headers = {"Authorization": f"Bearer {api_key}"}

    with httpx.Client(base_url=BASE_URL, headers=headers, timeout=TIMEOUT) as client:
        health = httpx.get(f"{BASE_URL}/health", timeout=TIMEOUT)
        check(health.status_code == 200 and health.json()["status"] == "ok", "health endpoint")

        openapi = client.get("/openapi.json")
        check(openapi.status_code == 200, "OpenAPI endpoint")

        first = client.post("/v1/accounts", json={"currency": "USD"})
        second = client.post("/v1/accounts", json={"currency": "USD"})
        check(first.status_code == 201 and second.status_code == 201, "create two accounts")
        source = first.json()["id"]
        destination = second.json()["id"]
        operator("fund", "--account-id", str(source), "--amount", "500")

        transfer_key = str(uuid.uuid4())
        payload = {
            "from_account_id": source,
            "to_account_id": destination,
            "amount": 100,
        }
        transfer = client.post(
            "/v1/transfers",
            json=payload,
            headers={"Idempotency-Key": transfer_key},
        )
        check(transfer.status_code == 201, "create transfer")

        replay = client.post(
            "/v1/transfers",
            json=payload,
            headers={"Idempotency-Key": transfer_key},
        )
        check(
            replay.status_code == 201
            and replay.json()["transfer_id"] == transfer.json()["transfer_id"]
            and replay.json()["replayed"] is True,
            "idempotent retry returns stored transfer",
        )

        conflict = client.post(
            "/v1/transfers",
            json={**payload, "amount": 101},
            headers={"Idempotency-Key": transfer_key},
        )
        check(conflict.status_code == 409, "idempotency key conflict")

        foreign = client.get(f"/v1/accounts/{source}", headers={"Authorization": "Bearer invalid"})
        check(foreign.status_code == 401, "invalid API key is rejected")

        statement = client.get(f"/v1/accounts/{source}/entries")
        check(
            statement.status_code == 200 and len(statement.json()["items"]) >= 1,
            "account statement",
        )

        reversal = client.post(
            f"/v1/transfers/{transfer.json()['transfer_id']}/reversal",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        check(reversal.status_code == 201, "reverse transfer")

        hold_source = client.post("/v1/accounts", json={"currency": "USD"}).json()["id"]
        hold_destination = client.post("/v1/accounts", json={"currency": "USD"}).json()["id"]
        operator("fund", "--account-id", str(hold_source), "--amount", "500")

        hold = client.post(
            "/v1/holds",
            json={
                "source_account_id": hold_source,
                "destination_account_id": hold_destination,
                "amount": 100,
            },
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        check(hold.status_code == 201 and hold.json()["status"] == "active", "create hold")

        capture = client.post(
            f"/v1/holds/{hold.json()['hold_id']}/capture",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        check(capture.status_code == 200 and capture.json()["status"] == "captured", "capture hold")

        void_source = client.post("/v1/accounts", json={"currency": "USD"}).json()["id"]
        void_destination = client.post("/v1/accounts", json={"currency": "USD"}).json()["id"]
        operator("fund", "--account-id", str(void_source), "--amount", "500")

        void_hold = client.post(
            "/v1/holds",
            json={
                "source_account_id": void_source,
                "destination_account_id": void_destination,
                "amount": 100,
            },
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        check(void_hold.status_code == 201, "create hold for void")

        voided = client.post(
            f"/v1/holds/{void_hold.json()['hold_id']}/void",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        check(voided.status_code == 200 and voided.json()["status"] == "voided", "void hold")

    report = operator("reconcile")
    check("RECONCILIATION OK" in report, "database reconciliation")

    print("\nContainer smoke test passed.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\nSMOKE TEST FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
