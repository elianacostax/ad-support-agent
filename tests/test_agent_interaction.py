"""Interacción amigable del agente: saludo, seguimiento y despedida."""
from unittest.mock import patch

from app.services.agent import ADSupportAgent
from app.services.approval_worker import (
    build_completion_message,
    build_rejection_message,
)

ENABLED_USER = {
    "username": "susuga",
    "enabled": True,
    "locked_out": False,
    "password_expired": False,
    "password_last_set": "2026-09-29T09:50:30",
}


def build_agent(name="Sergio Elian Acosta Gonzalez"):
    return ADSupportAgent(
        session_id="teams:conv-interaction",
        requester_id="requester-1",
        requester_name=name,
    )


def test_saludo_personalizado_presenta_capacidades():
    reply = build_agent().process("Hola")

    assert "¡Hola, Sergio!" in reply
    assert "Helios" in reply
    assert "Desbloquear una cuenta" in reply
    assert "Restablecer la contraseña" in reply
    assert "Consultar el estado" in reply
    assert "¿En qué puedo ayudarte hoy?" in reply


def test_saludo_sin_nombre_no_deja_coma_huerfana():
    reply = build_agent(name=None).process("buenos días")

    assert reply.startswith("¡Hola!")
    assert "Hola," not in reply


def test_gracias_pregunta_si_necesita_algo_mas():
    reply = build_agent().process("muchas gracias")

    assert "¡Con mucho gusto, Sergio!" in reply
    assert "¿Necesitas algo más?" in reply


def test_despedida_corta_la_conversacion():
    reply = build_agent().process("adiós")

    assert "¡Hasta pronto, Sergio!" in reply
    assert "excelente día" in reply


def test_no_tras_pregunta_de_seguimiento_se_despide():
    agent = build_agent()
    agent.process("gracias")

    reply = agent.process("no")

    assert "¡Hasta pronto, Sergio!" in reply


def test_si_tras_pregunta_de_seguimiento_pide_que_cuente():
    agent = build_agent()
    agent.process("gracias")

    reply = agent.process("sí")

    assert "Cuéntame" in reply


def test_consulta_de_estado_agrega_pregunta_de_seguimiento():
    with patch("app.services.agent.get_user", return_value=ENABLED_USER):
        reply = build_agent().process("estado de la cuenta susuga")

    assert "Estado de la cuenta 'susuga'" in reply
    assert reply.endswith("¿Necesitas algo más?")


def test_despedida_cancela_solicitud_pendiente():
    agent = build_agent()

    agent.process("ayúdame a desbloquear la cuenta")
    with patch("app.services.agent.write_audit") as mock_audit:
        reply = agent.process("hasta luego")

    assert "¡Hasta pronto, Sergio!" in reply
    assert agent.pending_action is None
    assert mock_audit.called
    assert mock_audit.call_args.kwargs["result"] == "CANCELLED"


def test_no_cancela_consulta_de_estado_pendiente():
    agent = build_agent()
    agent.process("consultar estado")

    with patch("app.services.agent.write_audit") as mock_audit:
        reply = agent.process("no")

    assert reply.startswith("Solicitud cancelada.")
    assert "¿Necesitas algo más?" in reply
    assert agent.pending_action is None
    assert mock_audit.called


def test_notificaciones_del_worker_preguntan_si_necesita_algo_mas():
    from types import SimpleNamespace

    approval = SimpleNamespace(
        id=7,
        ad_username="susuga",
        action="UNLOCK_ACCOUNT",
        status="COMPLETED",
        result="Cuenta desbloqueada.",
        approval_comments=None,
        temp_password=None,
    )

    assert build_completion_message(approval).endswith(
        "¿Necesitas algo más?"
    )
    assert build_rejection_message(approval).endswith(
        "¿Necesitas algo más?"
    )
