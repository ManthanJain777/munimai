"""Reproduction and privacy-safety tests for POST /api/products/search max_results 422."""

import logging

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

API_KEY = "diag-test-key"
AUTH = {"X-MunimAI-Api-Key": API_KEY}


def _make_app():
    class _FakeCursor(list):
        pass

    class _FakeProducts:
        def find(self, flt, proj):
            return _FakeCursor([])

    class _FakeDB:
        def __getitem__(self, name):
            return _FakeProducts()

    cfg = Settings(
        mongodb_uri="",
        mongodb_db_name="unused",
        store_id="sharma-kirana-demo-001",
        kipps_api_base_url="https://backend.kipps.ai",
        kipps_api_key="kipps-secret",
        kipps_auth_scheme="Api-Key",
        webhook_verify_signature=False,
        webhook_signature_header="",
        webhook_secret="",
        munimai_api_key=API_KEY,
    )
    return create_app(settings=cfg, dashboard_db=_FakeDB(), ping_fn=lambda: True)


def test_reproduce_possible_kipps_max_results_inputs_and_privacy_safe_diag(caplog) -> None:
    app = _make_app()
    caplog.set_level(logging.WARNING, logger="munimai.api.validation")

    with TestClient(app) as c:
        # 1. Accepted inputs (current model with strict=False)
        for accepted in ("5", "5.0"):
            r_ok = c.post(
                "/api/products/search",
                json={"query": "Amul butter", "max_results": accepted},
                headers=AUTH,
            )
            assert r_ok.status_code == 200

        r_missing = c.post(
            "/api/products/search",
            json={"query": "Amul butter"},
            headers=AUTH,
        )
        assert r_missing.status_code == 200

        # 2. Failing inputs — inspect exact error type and verify privacy-safe diagnostic
        failing_cases = [
            ("", "str", "int_parsing"),
            ("undefined", "str", "int_parsing"),
            (None, "NoneType", "int_type"),
        ]
        for raw_val, expected_type, expected_err_type in failing_cases:
            caplog.clear()
            secret_query = "SECRET_CUSTOMER_QUERY_9876543210"
            r = c.post(
                "/api/products/search",
                json={"query": secret_query, "max_results": raw_val},
                headers={**AUTH, "Authorization": "Bearer TOP_SECRET_HDR"},
            )
            assert r.status_code == 422
            assert r.json()["ok"] is False
            assert r.json()["status"] == "validation_error"

            joined = "\n".join(rec.getMessage() for rec in caplog.records)
            assert expected_err_type in joined
            assert f"TEMP_DIAG products/search max_results type={expected_type} repr={repr(raw_val)}" in joined
            # Privacy guarantees: NEVER log query, API key, Authorization header, or raw body.
            assert secret_query not in joined
            assert API_KEY not in joined
            assert "TOP_SECRET_HDR" not in joined
            assert "kipps-secret" not in joined
