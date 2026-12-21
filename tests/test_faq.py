"""Preguntas frecuentes básicas de Mesa de Ayuda."""
from unittest.mock import patch

from app.services.agent import ADSupportAgent
from app.services.faq import answer_faq, find_faq


def build_agent():
    return ADSupportAgent(
        session_id="teams:conv-faq",
        requester_id="requester-1",
        requester_name="Sergio Elian Acosta Gonzalez",
    )


def test_faq_vpn():
    reply = build_agent().process("¿Cómo puedo conectarme a la VPN?")

    assert "cliente de VPN corporativo" in reply
    assert reply.endswith("¿Necesitas algo más?")


def test_faq_cuenta_bloqueada():
    reply = build_agent().process("No puedo iniciar sesión en Windows")

    assert "intentos de inicio de sesión fallidos" in reply
    assert "desbloquear la cuenta <usuario>" in reply


def test_faq_cuenta_bloqueada_en_tercera_persona():
    reply = build_agent().process("Mi cuenta está bloqueada")

    assert "intentos de inicio de sesión fallidos" in reply


def test_faq_contrasena():
    reply = build_agent().process("¿Cómo restablecer mi contraseña?")

    assert "Ctrl + Alt + Supr" in reply
    assert "restablecer contraseña de <usuario>" in reply


def test_faq_equipo_lento():
    reply = build_agent().process("Mi computador está muy lento")

    assert "Guarda tu trabajo y reinicia el equipo" in reply


def test_faq_outlook():
    reply = build_agent().process("No me llegan correos")

    assert "Outlook" in reply


def test_faq_impresora():
    reply = build_agent().process("La impresora no imprime")

    assert "cola de impresión" in reply


def test_faq_red():
    reply = build_agent().process("No tengo internet")

    assert "Wi-Fi" in reply


def test_faq_teams():
    reply = build_agent().process("Teams no tiene audio")

    assert "micrófono" in reply


def test_faq_carpetas_compartidas():
    reply = build_agent().process("No puedo acceder a la carpeta compartida")

    assert "unidad de red" in reply


def test_faq_office():
    reply = build_agent().process("Excel no abre")

    assert "Reparar" in reply


def test_comando_de_restablecimiento_no_se_toma_como_faq():
    with patch(
        "app.services.agent.get_user",
        return_value={
            "username": "susuga",
            "enabled": True,
            "locked_out": False,
            "password_expired": False,
            "password_last_set": None,
        },
    ):
        reply = build_agent().process("restablecer contraseña de susuga")

    assert "¿Deseas solicitar el restablecimiento de contraseña?" in reply


def test_comando_de_desbloqueo_no_se_toma_como_faq():
    with patch(
        "app.services.agent.get_user",
        return_value={
            "username": "susuga",
            "enabled": True,
            "locked_out": True,
            "password_expired": False,
            "password_last_set": None,
        },
    ):
        reply = build_agent().process("desbloquear la cuenta susuga")

    assert "¿Deseas solicitar el desbloqueo?" in reply


def test_mensaje_desconocido_sigue_siendo_fallback():
    assert find_faq("cual fue el ganador del mundial") is None
    assert answer_faq("") is None

    reply = build_agent().process("cual fue el ganador del mundial")

    assert "Puedo ayudarte con el desbloqueo" in reply


def test_saludo_no_se_toma_como_faq():
    reply = build_agent().process("hola")

    assert "Soy Helios" in reply
