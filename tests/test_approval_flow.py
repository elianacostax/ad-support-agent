"""Flujo de aprobaciones: concurrencia, reintentos y notificación."""
import sys
import threading
import time
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

import app.services.approval_service as approval_service_module
import app.services.approval_worker as approval_worker
import app.services.teams_approval_service as tas
from app.db.database import Base
from app.models.approval_request import ApprovalRequest
from app.services.active_directory import TEMP_PASSWORD
from app.services.approval_service import (
    MAX_NOTIFICATION_ATTEMPTS,
    ApprovalService,
)
from app.services.teams_approval_service import TeamsApprovalService

ENABLED_USER = {
    "username": "susuga",
    "enabled": True,
    "locked_out": False,
    "password_expired": False,
    "password_last_set": "2026-09-29T09:50:30",
}


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'approvals.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(
        bind=engine,
        autocommit=False,
        autoflush=False,
    )

    yield factory

    engine.dispose()


def add_approval(session_factory, **overrides) -> int:
    values = {
        "requester_id": "requester-1",
        "conversation_id": "conv-1",
        "conversation_service_url": "https://smba.trafficmanager.net/",
        "ad_username": "susuga",
        "action": "PASSWORD_RESET",
        "status": "PENDING",
        "reason": "Solicitud de prueba",
        "graph_approval_id": "graph-approval-1",
    }
    values.update(overrides)

    with session_factory() as db:
        row = ApprovalRequest(**values)
        db.add(row)
        db.commit()
        db.refresh(row)
        return row.id


# ============================================================
# Sincronización con Graph
# ============================================================

def test_sync_graph_aprobada_actualiza_estado_y_fecha(
    session_factory,
    monkeypatch,
):
    request_id = add_approval(session_factory)

    class FakeTeamsApproval:
        def __init__(self, token):
            self.token = token

        def get_approval_result(self, graph_id):
            return {
                "status": "APPROVED",
                "approved_by": "approver-1",
                "comments": "Autorizado",
                "created_at": "2026-12-22T15:30:00Z",
            }

    monkeypatch.setattr(
        approval_service_module,
        "TeamsApprovalService",
        FakeTeamsApproval,
    )

    with session_factory() as db:
        result = ApprovalService(db).sync_graph_approval(
            request_id=request_id,
            graph_access_token="token",
        )

        assert result.status == "APPROVED"
        assert result.approved_by == "approver-1"
        assert result.approval_comments == "Autorizado"
        # SQLite devuelve DateTime sin tz; el instante guardado es el UTC.
        assert result.approved_at.replace(
            tzinfo=timezone.utc
        ) == datetime(
            2026,
            12,
            22,
            15,
            30,
            tzinfo=timezone.utc,
        )


def test_sync_graph_no_sobrescribe_decision_manual_concurrente(
    session_factory,
    monkeypatch,
):
    """Si la API decide mientras se consulta Graph, gana la decisión local."""
    request_id = add_approval(session_factory)

    class RacingTeamsApproval:
        def __init__(self, token):
            pass

        def get_approval_result(self, graph_id):
            # Otra sesión (p. ej. la API) rechaza mientras Graph dice APPROVED.
            with session_factory() as other:
                other.execute(
                    update(ApprovalRequest)
                    .where(ApprovalRequest.id == request_id)
                    .values(
                        status="REJECTED",
                        rejected_by="analista1",
                        approval_comments="Rechazo manual",
                    )
                )
                other.commit()

            return {
                "status": "APPROVED",
                "approved_by": "approver-1",
                "comments": "Aprobado en Graph",
                "created_at": None,
            }

    monkeypatch.setattr(
        approval_service_module,
        "TeamsApprovalService",
        RacingTeamsApproval,
    )

    with session_factory() as db:
        result = ApprovalService(db).sync_graph_approval(
            request_id=request_id,
            graph_access_token="token",
        )

        assert result.status == "REJECTED"
        assert result.rejected_by == "analista1"
        assert result.approval_comments == "Rechazo manual"


def test_sync_graph_no_revierte_estado_terminal_local(
    session_factory,
    monkeypatch,
):
    request_id = add_approval(
        session_factory,
        status="APPROVED",
    )

    class TeamsQueNoDebeConsultarse:
        def __init__(self, token):
            raise AssertionError("No debe consultar Graph si ya está aprobada")

    monkeypatch.setattr(
        approval_service_module,
        "TeamsApprovalService",
        TeamsQueNoDebeConsultarse,
    )

    with session_factory() as db:
        result = ApprovalService(db).sync_graph_approval(
            request_id=request_id,
            graph_access_token="token",
        )

        assert result.status == "APPROVED"


# ============================================================
# Ejecución en AD: sin doble ejecución
# ============================================================

def test_execute_no_duplica_reset_con_invocaciones_concurrentes(
    session_factory,
    monkeypatch,
):
    request_id = add_approval(
        session_factory,
        action="PASSWORD_RESET",
        status="APPROVED",
    )

    calls = []

    def slow_reset(username):
        calls.append(username)
        time.sleep(0.1)
        return {
            "reset": True,
            "temp_password": TEMP_PASSWORD,
        }

    monkeypatch.setattr(
        approval_service_module,
        "get_user",
        lambda username: ENABLED_USER,
    )
    monkeypatch.setattr(
        approval_service_module,
        "reset_user_password",
        slow_reset,
    )

    barrier = threading.Barrier(2)
    results = []
    errors = []

    def run():
        with session_factory() as db:
            service = ApprovalService(db)
            barrier.wait()

            try:
                results.append(
                    service.execute_approved_request(
                        request_id=request_id
                    )
                )
            except Exception as exc:  # pragma: no cover - diagnóstico
                errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]

    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join(timeout=10)

    assert not errors
    assert len(results) == 2
    assert calls == ["susuga"]
    assert {result.status for result in results} == {"COMPLETED"}


def test_execute_solicitud_ya_completada_no_toca_ad(
    session_factory,
    monkeypatch,
):
    request_id = add_approval(
        session_factory,
        status="COMPLETED",
        result="Ya ejecutada",
    )

    monkeypatch.setattr(
        approval_service_module,
        "get_user",
        lambda username: (_ for _ in ()).throw(
            AssertionError("No debe consultar AD")
        ),
    )

    with session_factory() as db:
        result = ApprovalService(db).execute_approved_request(
            request_id=request_id
        )

        assert result.status == "COMPLETED"
        assert result.result == "Ya ejecutada"


# ============================================================
# Notificación: idempotencia, reintentos y contraseña temporal
# ============================================================

def test_notificacion_fallida_se_reintenta_y_no_se_duplica(
    session_factory,
    monkeypatch,
):
    request_id = add_approval(
        session_factory,
        status="COMPLETED",
        result="Contraseña restablecida.",
    )

    sent = []
    outcomes = [False, True]

    def fake_notify(
        requester_id,
        message,
        conversation_id=None,
        conversation_service_url=None,
    ):
        sent.append(
            {
                "requester_id": requester_id,
                "message": message,
                "conversation_id": conversation_id,
                "conversation_service_url": conversation_service_url,
            }
        )
        return outcomes.pop(0)

    monkeypatch.setattr(
        approval_worker,
        "_notify_requester",
        fake_notify,
    )

    with session_factory() as db:
        service = ApprovalService(db)
        approval = service.get_request(request_id)

        assert approval_worker._notify_and_record(
            service,
            approval,
            rejection=False,
        ) is False

        db.refresh(approval)
        assert approval.notification_attempts == 1
        assert approval.notified_at is None

        assert approval_worker._notify_and_record(
            service,
            approval,
            rejection=False,
        ) is True

        db.refresh(approval)
        assert approval.notification_attempts == 2
        assert approval.notified_at is not None

        # Tercer intento: ya notificada, no se envía otra vez.
        assert approval_worker._notify_and_record(
            service,
            approval,
            rejection=False,
        ) is True

    assert len(sent) == 2
    # La contraseña temporal fija se recupera al reintentar sin BD.
    assert TEMP_PASSWORD in sent[1]["message"]
    assert "cambiarla al iniciar sesión" in sent[1]["message"]
    assert sent[1]["conversation_id"] == "conv-1"


def test_notificacion_agota_reintentos(session_factory, monkeypatch):
    request_id = add_approval(
        session_factory,
        status="FAILED",
        result="Error de AD",
    )

    monkeypatch.setattr(
        approval_worker,
        "_notify_requester",
        lambda *args, **kwargs: False,
    )

    with session_factory() as db:
        service = ApprovalService(db)

        for _ in range(MAX_NOTIFICATION_ATTEMPTS):
            approval = service.get_request(request_id)
            assert approval_worker._notify_and_record(
                service,
                approval,
                rejection=False,
            ) is False

        approval = service.get_request(request_id)
        assert (
            approval.notification_attempts
            == MAX_NOTIFICATION_ATTEMPTS
        )
        assert approval.notified_at is None
        assert service.list_unnotified() == []


def test_list_unnotified_excluye_fallbacks_sin_graph(
    session_factory,
):
    add_approval(
        session_factory,
        status="COMPLETED",
        graph_approval_id=None,
    )

    with session_factory() as db:
        assert ApprovalService(db).list_unnotified() == []


def test_worker_reintenta_notificacion_y_usa_mensaje_de_rechazo(
    session_factory,
    monkeypatch,
):
    request_id = add_approval(
        session_factory,
        status="REJECTED",
        rejected_by="analista1",
        approval_comments="Política de seguridad",
        rejected_at=datetime.now(timezone.utc),
    )

    sent = []
    results = [False, True]

    def fake_notify(requester_id, message, **kwargs):
        sent.append(message)
        return results.pop(0)

    monkeypatch.setattr(approval_worker, "SessionLocal", session_factory)
    monkeypatch.setattr(approval_worker, "write_audit", lambda **kwargs: None)
    monkeypatch.setattr(
        approval_worker,
        "_notify_requester",
        fake_notify,
    )

    approval_worker.process_pending_approvals()

    with session_factory() as db:
        row = db.get(ApprovalRequest, request_id)
        assert row.status == "REJECTED"
        assert row.notification_attempts == 1
        assert row.notified_at is None

    approval_worker.process_pending_approvals()

    with session_factory() as db:
        row = db.get(ApprovalRequest, request_id)
        assert row.notification_attempts == 2
        assert row.notified_at is not None

    assert len(sent) == 2
    assert "RECHAZADA" in sent[1]
    assert "Política de seguridad" in sent[1]


def test_worker_ejecuta_aprobada_colgada_sin_pedir_token_graph(
    session_factory,
    monkeypatch,
):
    request_id = add_approval(
        session_factory,
        status="APPROVED",
        action="PASSWORD_RESET",
    )

    monkeypatch.setattr(approval_worker, "SessionLocal", session_factory)
    monkeypatch.setattr(approval_worker, "write_audit", lambda **kwargs: None)
    monkeypatch.setattr(
        approval_worker,
        "acquire_approval_token",
        lambda: (_ for _ in ()).throw(
            AssertionError("No debe pedir token para una ya aprobada")
        ),
    )
    monkeypatch.setattr(
        approval_service_module,
        "get_user",
        lambda username: ENABLED_USER,
    )
    monkeypatch.setattr(
        approval_service_module,
        "reset_user_password",
        lambda username: {
            "reset": True,
            "temp_password": TEMP_PASSWORD,
        },
    )
    notified = []
    monkeypatch.setattr(
        approval_worker,
        "_notify_requester",
        lambda requester_id, message, **kwargs: (
            notified.append(message) or True
        ),
    )

    approval_worker.process_pending_approvals()

    with session_factory() as db:
        row = db.get(ApprovalRequest, request_id)
        assert row.status == "COMPLETED"
        assert row.notified_at is not None

    assert len(notified) == 1
    assert TEMP_PASSWORD in notified[0]


def test_notify_requester_usa_app_send_con_service_url(monkeypatch):
    sent = []

    class FakeTeamsApp:
        async def send(
            self,
            conversation_id,
            message,
            *,
            service_url=None,
        ):
            sent.append((conversation_id, message, service_url))

    main_module = sys.modules["__main__"]
    monkeypatch.setattr(
        main_module,
        "teams_app",
        FakeTeamsApp(),
        raising=False,
    )
    monkeypatch.setattr(main_module, "_MAIN_LOOP", None, raising=False)

    assert approval_worker._notify_requester(
        "requester-1",
        "Hola",
        conversation_id="conv-1",
        conversation_service_url="https://smba.trafficmanager.net/",
    ) is True

    assert sent == [
        (
            "conv-1",
            "Hola",
            "https://smba.trafficmanager.net/",
        )
    ]


# ============================================================
# Reintentos GET de respuestas de Graph
# ============================================================

def _graph_response(status_code: int, payload=None):
    response = MagicMock()
    response.status_code = status_code
    response.ok = 200 <= status_code < 300
    response.text = f"HTTP {status_code}"

    if payload is None:
        response.json.side_effect = ValueError("sin json")
    else:
        response.json.return_value = payload

    return response


def test_get_approval_responses_reintenta_errores_transitorios():
    service = TeamsApprovalService("token")
    payload = {
        "value": [
            {
                "response": "Approve",
                "comments": "ok",
            }
        ]
    }

    with patch.object(tas.requests, "get") as mock_get, \
         patch.object(tas.time, "sleep") as mock_sleep:
        mock_get.side_effect = [
            _graph_response(500),
            _graph_response(429),
            _graph_response(200, payload),
        ]

        result = service.get_approval_responses("approval-1")

    assert result == payload
    assert mock_get.call_count == 3
    assert mock_sleep.call_count == 2


def test_get_approval_responses_falla_tras_agotar_reintentos():
    service = TeamsApprovalService("token")

    with patch.object(tas.requests, "get") as mock_get, \
         patch.object(tas.time, "sleep"):
        mock_get.side_effect = [
            _graph_response(503),
            _graph_response(503),
            _graph_response(503),
        ]

        with pytest.raises(RuntimeError) as exc:
            service.get_approval_responses("approval-1")

    assert "HTTP 503" in str(exc.value)
    assert mock_get.call_count == 3


def test_get_approval_responses_reintenta_errores_de_red():
    service = TeamsApprovalService("token")

    with patch.object(tas.requests, "get") as mock_get, \
         patch.object(tas.time, "sleep"):
        mock_get.side_effect = [
            tas.requests.ConnectionError("sin red"),
            tas.requests.ConnectionError("sin red"),
            tas.requests.ConnectionError("sin red"),
        ]

        with pytest.raises(RuntimeError) as exc:
            service.get_approval_responses("approval-1")

    assert "3 intentos" in str(exc.value)
    assert mock_get.call_count == 3


def test_get_approval_result_aprobada():
    service = TeamsApprovalService("token")

    with patch.object(
        service,
        "get_approval_responses",
        return_value={
            "value": [
                {
                    "response": "Approve",
                    "comments": "Autorizado",
                    "createdBy": {"user": {"id": "approver-1"}},
                    "createdDateTime": "2026-12-22T15:30:00Z",
                }
            ]
        },
    ):
        result = service.get_approval_result("approval-1")

    assert result["status"] == "APPROVED"
    assert result["approved_by"] == "approver-1"
    assert result["comments"] == "Autorizado"


# ============================================================
# Creación de solicitudes: la aprobación es obligatoria (fallo cerrado)
# ============================================================

@pytest.mark.parametrize(
    "action",
    ["PASSWORD_RESET", "UNLOCK_ACCOUNT"],
)
def test_create_request_sin_token_queda_failed_sin_tocar_ad(
    session_factory,
    monkeypatch,
    action,
):
    monkeypatch.setattr(
        approval_service_module,
        "reset_user_password",
        lambda username: pytest.fail(
            "No debe restablecer contraseña sin aprobación"
        ),
    )
    monkeypatch.setattr(
        approval_service_module,
        "unlock_user",
        lambda username: pytest.fail(
            "No debe desbloquear sin aprobación"
        ),
    )

    with session_factory() as db:
        service = ApprovalService(db)

        with pytest.raises(RuntimeError) as exc:
            service.create_request(
                requester_id="requester-1",
                ad_username="susuga",
                action=action,
                graph_access_token=None,
            )

        assert "No fue posible crear la aprobación" in str(exc.value)

        row = db.query(ApprovalRequest).one()
        assert row.status == "FAILED"
        assert row.graph_approval_id is None
        assert "No fue posible crear la aprobación" in row.result


def test_create_request_error_de_graph_queda_failed_sin_tocar_ad(
    session_factory,
    monkeypatch,
):
    monkeypatch.setattr(
        approval_service_module,
        "reset_user_password",
        lambda username: pytest.fail(
            "No debe restablecer contraseña sin aprobación"
        ),
    )

    class FailingTeamsApproval:
        def __init__(self, token):
            self.token = token

        def create_unlock_approval(self, **kwargs):
            raise RuntimeError("Graph no disponible")

    monkeypatch.setattr(
        approval_service_module,
        "TeamsApprovalService",
        FailingTeamsApproval,
    )

    with session_factory() as db:
        service = ApprovalService(db)

        with pytest.raises(RuntimeError):
            service.create_request(
                requester_id="requester-1",
                ad_username="susuga",
                action="PASSWORD_RESET",
                graph_access_token="token",
            )

        row = db.query(ApprovalRequest).one()
        assert row.status == "FAILED"
        assert row.graph_approval_id is None
