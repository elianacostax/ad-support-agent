"""Flujo conversacional de cambio/restablecimiento de contraseña."""
from types import SimpleNamespace
from unittest.mock import patch

from app.services.agent import ADSupportAgent
from app.services.intent import detect_intent, extract_username

ENABLED_USER = {
    "username": "susuga",
    "enabled": True,
    "locked_out": False,
    "password_expired": False,
    "password_last_set": "2026-09-29T09:50:30",
}


def build_agent():
    return ADSupportAgent(
        session_id="teams:conv-password",
        requester_id="requester-1",
        requester_name="Sergio Elian Acosta Gonzalez",
    )


def test_verbos_comunes_no_se_toman_como_usuario():
    for message in (
        "recuperar mi contraseña",
        "necesito recuperar mi contraseña",
        "no recuerdo mi contraseña",
        "olvide mi contraseña",
        "reseteame la contraseña",
        "quiero cambiar mi contraseña",
        "quiero cambiar mi clave",
    ):
        assert extract_username(message) is None, message


def test_recuperar_contraseña_inicia_flujo_y_pide_usuario():
    reply = build_agent().process("recuperar mi contraseña")

    assert reply == "Claro. ¿Cuál es tu usuario de red?"


def test_clave_se_reconoce_como_restablecimiento():
    assert detect_intent("quiero cambiar mi clave") == "password_reset"
    assert detect_intent("olvide la clave de mi cuenta") == "password_reset"
    assert extract_username("cambiar clave de susuga") == "susuga"


def test_flujo_completo_con_clave_y_confirmacion_natural():
    agent = build_agent()

    assert agent.process("quiero cambiar mi clave") == (
        "Claro. ¿Cuál es tu usuario de red?"
    )

    with patch("app.services.agent.get_user", return_value=ENABLED_USER):
        reply = agent.process("susuga")

    assert "¿Deseas solicitar el restablecimiento de contraseña?" in reply

    approval = SimpleNamespace(
        id=101,
        status="PENDING",
        temp_password=None,
    )

    with patch(
        "app.services.agent.acquire_approval_token",
        return_value={"access_token": "token"},
    ), patch("app.services.agent.SessionLocal"), patch(
        "app.services.agent.ApprovalService"
    ) as service_cls, patch("app.services.agent.write_audit"), patch(
        "app.services.conversation_store.get_conversation",
        return_value=None,
    ):
        service_cls.return_value.create_request.return_value = approval

        reply = agent.process("Sí, por favor")

    assert "La solicitud de restablecimiento de contraseña" in reply
    assert "solicitud: 101" in reply
    assert "¿Necesitas algo más?" in reply
    assert agent.pending_action is None


def test_error_obteniendo_token_no_impide_fallar_cerrado():
    agent = build_agent()

    with patch("app.services.agent.get_user", return_value=ENABLED_USER):
        reply = agent.process("cambiar contraseña de susuga")

    assert "¿Deseas solicitar el restablecimiento" in reply

    with patch(
        "app.services.agent.acquire_approval_token",
        side_effect=RuntimeError("ROPC rechazado"),
    ), patch("app.services.agent.SessionLocal"), patch(
        "app.services.agent.ApprovalService"
    ) as service_cls, patch("app.services.agent.write_audit"), patch(
        "app.services.conversation_store.get_conversation",
        return_value=None,
    ):
        service_cls.return_value.create_request.side_effect = RuntimeError(
            "No fue posible crear la aprobación en Microsoft Teams."
        )

        reply = agent.process("sí")

    assert "No fue posible crear la aprobación" in reply
    assert "Contraseña temporal" not in reply
    assert (
        service_cls.return_value.create_request.call_args.kwargs[
            "graph_access_token"
        ]
        is None
    )
