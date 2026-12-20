"""Integration tests for FastAPI backend endpoints, SQLite CRUD, analytics, and ML parity."""

from __future__ import annotations

import json
from pathlib import Path

import joblib
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.db.database import Base, get_db
from backend.app.main import create_app
from ml.config import DETAILED_MODEL_PATH, MODEL_METADATA_PATH, QUICK_MODEL_PATH
from ml.preprocessing import clean_record


@pytest.fixture()
def client(tmp_path: Path):
    """Provide FastAPI TestClient wired to an isolated temporary SQLite database."""
    db_file = tmp_path / "test_jobshield.db"
    test_engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    TestingSessionLocal = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    Base.metadata.create_all(bind=test_engine)

    app = create_app()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as tc:
        yield tc

    app.dependency_overrides.clear()
    test_engine.dispose()


def test_health_models_and_metrics_endpoints(client: TestClient) -> None:
    """Verify startup-loaded models, exact thresholds, and metrics endpoint."""
    metadata = json.loads(MODEL_METADATA_PATH.read_text(encoding="utf-8"))

    health = client.get("/api/health")
    assert health.status_code == 200
    h_data = health.json()
    assert h_data["status"] == "ok"
    assert h_data["database_connected"] is True
    assert set(h_data["loaded_modes"]) == {"detailed", "quick"}
    assert h_data["thresholds"]["quick"] == metadata["models"]["quick"]["selected_threshold"]
    assert h_data["thresholds"]["detailed"] == metadata["models"]["detailed"]["selected_threshold"]

    models_resp = client.get("/api/models")
    assert models_resp.status_code == 200
    assert models_resp.json()["model_version"] == metadata["model_version"]

    metrics_resp = client.get("/api/metrics")
    assert metrics_resp.status_code == 200
    m_data = metrics_resp.json()
    assert "validation_cv_comparison" in m_data
    assert "held_out_test_evaluation" in m_data
    assert m_data["held_out_test_evaluation"]["quick"]["test_rows"] == 3576


def test_empty_analytics_state(client: TestClient) -> None:
    """Verify analytics returns zero counts and empty state with no seeded fake data."""
    resp = client.get("/api/analytics")
    assert resp.status_code == 200
    data = resp.json()
    assert data["is_empty"] is True
    assert data["total_analyzed"] == 0
    assert data["fraudulent_count"] == 0
    assert data["legitimate_count"] == 0
    assert data["recent_predictions"] == []


def test_input_validation_rejects_blank_short_and_oversized_payloads(client: TestClient) -> None:
    """Verify Pydantic validation rejects invalid Quick and Detailed submissions."""
    # Blank Quick Scan
    assert client.post("/api/predict", json={"full_text": "   "}).status_code == 422
    # Too short Quick Scan
    assert client.post("/api/predict", json={"scan_mode": "quick", "full_text": "Too short"}).status_code == 422
    # Oversized Quick Scan (> 30000 chars)
    assert client.post("/api/predict", json={"full_text": "x" * 30050}).status_code == 422
    # Detailed Scan missing title
    assert client.post(
        "/api/predict",
        json={"scan_mode": "detailed", "title": " ", "description": "Valid detailed description with enough length."},
    ).status_code == 422
    # Invalid scan_mode
    assert client.post("/api/predict", json={"scan_mode": "invalid", "full_text": "x" * 40}).status_code == 422


def test_quick_and_detailed_predict_parity_xai_and_history_crud(client: TestClient) -> None:
    """Verify inference parity vs joblib, threshold consistency, privacy flag, history CRUD, and analytics."""
    metadata = json.loads(MODEL_METADATA_PATH.read_text(encoding="utf-8"))
    quick_thr = metadata["models"]["quick"]["selected_threshold"]
    detailed_thr = metadata["models"]["detailed"]["selected_threshold"]

    scam_text = (
        "Remote Data Entry Clerk - Immediate Start! Earn $600 daily working from home with no experience required. "
        "Apply immediately via WhatsApp or email fastpay@gmail.com. A refundable $45 registration fee is required."
    )
    # 1. Quick Scan (default scan_mode='quick')
    r_quick = client.post("/api/predict", json={"full_text": scam_text})
    assert r_quick.status_code == 200
    q_data = r_quick.json()
    assert q_data["scan_mode"] == "quick"
    assert q_data["saved_to_history"] is True
    assert q_data["history_id"] is not None
    assert q_data["threshold_used"] == quick_thr

    # Parity check against raw joblib model
    q_pipe = joblib.load(QUICK_MODEL_PATH)
    expected_q_prob = float(q_pipe.predict_proba(pd.DataFrame([clean_record({"title": "", "description": scam_text})]))[0, 1])
    assert abs(q_data["fraud_probability"] - expected_q_prob) < 1e-12

    # Consistency between risk_level, classification, and threshold
    if q_data["fraud_probability"] >= quick_thr:
        assert q_data["predicted_label"] == 1
        assert q_data["classification"] == "Potentially Fraudulent"
        assert q_data["risk_level"] == "High"
    else:
        assert q_data["predicted_label"] == 0
        assert q_data["classification"] == "Likely Legitimate"
        assert q_data["risk_level"] in {"Moderate", "Low"}

    assert len(q_data["top_positive_features"]) > 0
    assert len(q_data["highlighted_phrases"]) > 0
    assert len(q_data["independent_warnings"]) > 0

    # 2. Detailed Scan
    detailed_payload = {
        "scan_mode": "detailed",
        "title": "Senior Backend Software Engineer",
        "company_profile": "Acme Cloud Systems builds enterprise observability platforms globally.",
        "description": "Design and operate scalable Python and Go microservices, PostgreSQL databases, and CI/CD pipelines.",
        "requirements": "5+ years production Python, SQL, Docker, Kubernetes, automated testing.",
        "benefits": "Health insurance, 401k matching, paid parental leave.",
        "location": "US, NY, New York",
        "employment_type": "Full-time",
        "required_experience": "Mid-Senior level",
        "required_education": "Bachelor's Degree",
        "industry": "Computer Software",
        "function": "Engineering",
        "telecommuting": 0,
        "has_company_logo": 1,
        "has_questions": 1,
    }
    r_det = client.post("/api/predict", json=detailed_payload)
    assert r_det.status_code == 200
    d_data = r_det.json()
    assert d_data["scan_mode"] == "detailed"
    assert d_data["threshold_used"] == detailed_thr
    assert d_data["predicted_label"] == 0
    assert d_data["classification"] == "Likely Legitimate"
    assert d_data["risk_level"] in {"Low", "Moderate"}

    d_pipe = joblib.load(DETAILED_MODEL_PATH)
    expected_d_prob = float(d_pipe.predict_proba(pd.DataFrame([clean_record(detailed_payload)]))[0, 1])
    assert abs(d_data["fraud_probability"] - expected_d_prob) < 1e-12

    # 3. Privacy mode (save_history=False) does not persist
    r_priv = client.post("/api/predict", json={"full_text": scam_text, "save_history": False})
    assert r_priv.status_code == 200
    assert r_priv.json()["saved_to_history"] is False
    assert r_priv.json()["history_id"] is None

    # 4. Analytics reflects exact 2 persisted predictions
    r_ana = client.get("/api/analytics")
    assert r_ana.status_code == 200
    ana = r_ana.json()
    assert ana["is_empty"] is False
    assert ana["total_analyzed"] == 2
    assert ana["fraudulent_count"] + ana["legitimate_count"] == 2

    # 5. History list search, filter, sort, detail, delete, clear
    r_hist = client.get("/api/history", params={"search": "Backend", "scan_mode": "detailed"})
    assert r_hist.status_code == 200
    h_list = r_hist.json()
    assert h_list["total"] == 1
    det_id = h_list["items"][0]["id"]

    r_detail = client.get(f"/api/history/{det_id}")
    assert r_detail.status_code == 200
    assert r_detail.json()["result_payload"]["display_title"] == "Senior Backend Software Engineer"

    assert client.delete(f"/api/history/{det_id}").status_code == 200
    assert client.get(f"/api/history/{det_id}").status_code == 404
    assert client.delete(f"/api/history/{det_id}").status_code == 404

    r_clear = client.delete("/api/history")
    assert r_clear.status_code == 200
    assert r_clear.json()["deleted_count"] == 1
    assert client.get("/api/analytics").json()["is_empty"] is True


def test_legacy_sqlite_migration_preserves_existing_records(tmp_path: Path) -> None:
    """Verify init_db migrates a pre-existing DB without overall_assessment and preserves rows."""
    import sqlite3
    from backend.app.db.database import init_db

    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_file)
    conn.execute(
        """
        CREATE TABLE prediction_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at DATETIME NOT NULL,
            scan_mode VARCHAR(16) NOT NULL,
            title VARCHAR(300) NOT NULL,
            company_hint VARCHAR(200) NOT NULL,
            input_excerpt VARCHAR(320) NOT NULL,
            input_payload_json TEXT NOT NULL,
            result_payload_json TEXT NOT NULL,
            predicted_label INTEGER NOT NULL,
            classification VARCHAR(40) NOT NULL,
            fraud_probability FLOAT NOT NULL,
            risk_score FLOAT NOT NULL,
            risk_level VARCHAR(16) NOT NULL,
            threshold_used FLOAT NOT NULL,
            model_version VARCHAR(32) NOT NULL,
            warning_count INTEGER NOT NULL,
            processing_time_ms FLOAT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO prediction_records (
            created_at, scan_mode, title, company_hint, input_excerpt,
            input_payload_json, result_payload_json, predicted_label,
            classification, fraud_probability, risk_score, risk_level,
            threshold_used, model_version, warning_count, processing_time_ms
        ) VALUES (
            '2026-12-17 00:00:00', 'quick', 'Legacy Job', 'Unspecified', 'Excerpt...',
            '{}', '{"independent_warnings": []}', 0,
            'Likely Legitimate', 0.05, 5.0, 'Low',
            0.2985, '1.0.0', 0, 12.0
        )
        """
    )
    conn.commit()
    conn.close()

    legacy_engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    init_db(target_engine=legacy_engine)

    TestingSession = sessionmaker(bind=legacy_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    app = create_app()
    app.dependency_overrides[get_db] = lambda: TestingSession()

    with TestClient(app) as tc:
        hist = tc.get("/api/history").json()
        assert hist["total"] == 1
        assert hist["items"][0]["title"] == "Legacy Job"
        assert hist["items"][0]["overall_assessment"] == "Low concern"

        detail = tc.get("/api/history/1").json()
        assert detail["result_payload"]["overall_assessment"] == "Low concern"

    app.dependency_overrides.clear()
    legacy_engine.dispose()


def test_public_session_isolation_prevents_cross_user_access(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify PUBLIC_ISOLATION_MODE prevents users from reading, analyzing, or deleting other sessions' records."""
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "PUBLIC_ISOLATION_MODE", True)

    db_file = tmp_path / "public_space.db"
    pub_engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    TestingSession = sessionmaker(bind=pub_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=pub_engine)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: TestingSession()

    text = "Remote Data Entry Clerk! Earn $550 daily! Apply via WhatsApp or scammer@gmail.com."
    headers_a = {"X-JobShield-Session": "session_alpha_12345"}
    headers_b = {"X-JobShield-Session": "session_beta_67890"}

    with TestClient(app) as tc:
        # User A creates prediction
        res_a = tc.post("/api/predict", json={"full_text": text}, headers=headers_a)
        assert res_a.status_code == 200
        id_a = res_a.json()["history_id"]
        assert id_a is not None

        # User B cannot see User A's history, detail, or analytics
        assert tc.get("/api/history", headers=headers_b).json()["total"] == 0
        assert tc.get(f"/api/history/{id_a}", headers=headers_b).status_code == 404
        assert tc.get("/api/analytics", headers=headers_b).json()["is_empty"] is True

        # User B cannot delete User A's record or clear User A's history
        assert tc.delete(f"/api/history/{id_a}", headers=headers_b).status_code == 404
        assert tc.delete("/api/history", headers=headers_b).json()["deleted_count"] == 0

        # Unscoped caller also isolated
        assert tc.get("/api/history").json()["total"] == 0
        assert tc.post("/api/predict", json={"full_text": text}).json()["saved_to_history"] is False

        # User A still sees and can delete their own record
        assert tc.get("/api/history", headers=headers_a).json()["total"] == 1
        assert tc.delete(f"/api/history/{id_a}", headers=headers_a).status_code == 200

    app.dependency_overrides.clear()
    pub_engine.dispose()


def test_spa_serving_and_api_404_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify FastAPI serves built React SPA routes without intercepting /api/* 404s."""
    from backend.app.core.config import BASE_DIR, settings

    dist_path = BASE_DIR / "frontend" / "dist"
    assert (dist_path / "index.html").is_file(), "Run frontend production build first."

    monkeypatch.setattr(settings, "FRONTEND_DIST_DIR", dist_path)
    db_file = tmp_path / "spa_test.db"
    spa_engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    TestingSession = sessionmaker(bind=spa_engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=spa_engine)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: TestingSession()

    with TestClient(app) as tc:
        r_root = tc.get("/")
        assert r_root.status_code == 200
        assert "JobShield AI" in r_root.text

        r_spa = tc.get("/scanner")
        assert r_spa.status_code == 200
        assert "JobShield AI" in r_spa.text

        r_api_ok = tc.get("/api/health")
        assert r_api_ok.status_code == 200

        r_api_404 = tc.get("/api/does-not-exist")
        assert r_api_404.status_code == 404
        assert r_api_404.json()["detail"] == "API endpoint not found."

    app.dependency_overrides.clear()
    spa_engine.dispose()


def test_chrome_extension_cors_headers_allowed(client: TestClient) -> None:
    """Verify FastAPI allows CORS preflight and requests from chrome-extension:// origins."""
    origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
    pre = client.options(
        "/api/predict",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-jobshield-session",
        },
    )
    assert pre.status_code == 200
    assert pre.headers.get("access-control-allow-origin") == origin

    health = client.get("/api/health", headers={"Origin": origin})
    assert health.status_code == 200
    assert health.headers.get("access-control-allow-origin") == origin
