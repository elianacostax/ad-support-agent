import re
import unicodedata
from datetime import datetime, timedelta, timezone

from app.db.database import SessionLocal
from app.services.active_directory import get_user
from app.services.approval_service import ApprovalService
from app.services.audit import write_audit
from app.services.faq import answer_faq
from app.services.intent import detect_intent, extract_username, is_stopword
from app.services.microsoft_auth import acquire_approval_token

CONFIRMATION_TIMEOUT_MINUTES = 2

FOLLOW_UP_QUESTION = "¿Necesitas algo más?"

_GREETING_PHRASES = {
    "hola",
    "holi",
    "buenas",
    "buenos dias",
    "buenas tardes",
    "buenas noches",
    "hola buenas",
    "hola buenos dias",
    "hola buenas tardes",
    "hola buenas noches",
    "hola helios",
    "buenas helios",
    "buenos dias helios",
    "buenas tardes helios",
    "buenas noches helios",
    "hey",
    "hello",
    "hi",
    "saludos",
    "que tal",
    "como estas",
    "como esta",
}

_THANKS_PHRASES = {
    "gracias",
    "muchas gracias",
    "mil gracias",
    "gracias por la ayuda",
    "gracias por todo",
    "gracias por tu ayuda",
    "muy amable",
    "te agradezco",
    "se agradece",
}

_FAREWELL_PHRASES = {
    "adios",
    "chao",
    "chau",
    "hasta luego",
    "hasta pronto",
    "hasta manana",
    "nos vemos",
    "bye",
    "goodbye",
    "me voy",
    "eso es todo",
    "eso seria todo",
    "es todo",
    "nada",
    "nada mas",
    "nada mas gracias",
    "gracias eso es todo",
    "gracias eso seria todo",
    "listo gracias",
    "no",
    "no gracias",
    "no muchas gracias",
    "no por ahora",
    "por ahora no",
    "no necesito nada mas",
    "no necesito mas",
    "estoy bien",
    "estoy bien gracias",
    "todo bien",
    "todo bien gracias",
    "ok gracias",
    "perfecto gracias",
    "vale gracias",
}

_AFFIRMATIVE_PHRASES = {
    "si",
    "si por favor",
    "claro",
    "claro que si",
    "por favor",
    "perfecto",
    "de acuerdo",
    "ok",
    "okay",
    "dale",
    "listo",
}

# Saludos/despedidas que no deben confundirse con la respuesta "no"
# de una confirmación pendiente.
_EXPLICIT_FAREWELL_PHRASES = _FAREWELL_PHRASES - {"no"}

# Respuestas afirmativas/negativas a la confirmación de una solicitud.
# Se comparan sobre texto normalizado (sin acentos ni signos).
_CONFIRMATION_YES_PHRASES = _AFFIRMATIVE_PHRASES | {
    "si",
    "si gracias",
    "si claro",
    "confirmo",
    "confirmar",
    "confirmado",
    "correcto",
    "afirmativo",
    "hazlo",
    "adelante",
    "desbloqueala",
    "desbloquearla",
    "desbloquea",
    "restablecela",
    "restablecerla",
    "restablece",
}

_CONFIRMATION_NO_PHRASES = {
    "no",
    "no gracias",
    "no por favor",
    "no por ahora",
    "cancelar",
    "cancela",
    "cancelado",
    "dejalo",
}


def _normalize_text(message: str) -> str:
    normalized = unicodedata.normalize("NFKD", message)
    normalized = "".join(
        char for char in normalized if not unicodedata.combining(char)
    )
    normalized = normalized.casefold()
    return re.sub(r"[^a-z0-9]+", " ", normalized).strip()


class ADSupportAgent:
    def __init__(
        self,
        session_id: str,
        requester_id: str | None = None,
        requester_name: str | None = None,
    ):
        self.session_id = session_id
        self.requester_id = requester_id
        self.requester_name = requester_name

        self.pending_action: str | None = None
        self.pending_username: str | None = None
        self.pending_at: datetime | None = None
        self.awaiting_follow_up: bool = False

    def process(self, message: str) -> str:
        message = message.strip()

        if not message:
            return "¿En qué puedo ayudarte?"

        if self.pending_action in {"unlock", "password_reset", "status_username"} and self._is_pending_expired():
            username = self.pending_username

            was_password_reset = self.pending_action == "password_reset"
            was_unlock = self.pending_action == "unlock"
            was_status = self.pending_action == "status_username"

            write_audit(
                session_id=self.session_id,
                requester_id=self.requester_id,
                action=(
                    "PASSWORD_RESET"
                    if was_password_reset
                    else ("UNLOCK" if was_unlock else "STATUS")
                ),
                username=username,
                result="EXPIRED",
                reason="CONFIRMATION_TIMEOUT",
            )

            self._reset()

            if was_password_reset:
                return self._finish(
                    "La solicitud de restablecimiento de contraseña "
                    "ha vencido por tiempo de espera. Por seguridad, "
                    "debes iniciar nuevamente la solicitud."
                )

            if was_unlock:
                return self._finish(
                    "La solicitud de desbloqueo ha vencido por tiempo de espera. "
                    "Por seguridad, debes iniciar nuevamente la solicitud."
                )

            return self._finish(
                "La consulta de estado ha vencido por tiempo de espera. "
                "Debes iniciarla nuevamente."
            )

        if self.pending_action and self._is_explicit_farewell(message):
            self._cancel_pending_request(reason="USER_FAREWELL")
            self._reset()
            return self._farewell()

        if self.pending_action in {"unlock", "password_reset"}:
            if not self.pending_username:
                username = extract_username(message)

                if username:
                    return self._check_account(
                        username,
                        for_password_reset=(
                            self.pending_action == "password_reset"
                        ),
                    )

                text = _normalize_text(message)

                # Respuestas de confirmación antes de tener usuario:
                # no deben tomarse como nombre de usuario.
                if text in {
                    "no", "cancelar", "cancela", "cancelado", "dejalo",
                }:
                    was_password_reset = (
                        self.pending_action == "password_reset"
                    )

                    write_audit(
                        session_id=self.session_id,
                        requester_id=self.requester_id,
                        action=(
                            "PASSWORD_RESET_REQUEST"
                            if was_password_reset
                            else "UNLOCK_REQUEST"
                        ),
                        username=None,
                        result="CANCELLED",
                        reason="USER_DECLINED",
                    )

                    self._reset()

                    return self._finish("Solicitud cancelada.")

                if text in {
                    "si", "si por favor", "si claro", "confirmo",
                    "confirmar", "por favor", "claro", "ok", "dale",
                }:
                    return "¿Cuál es tu usuario de red?"

                if self._looks_like_username(message):
                    return self._check_account(
                        message,
                        for_password_reset=(
                            self.pending_action == "password_reset"
                        ),
                    )

                return "¿Cuál es tu usuario de red?"

            return self._handle_confirmation(message)

        if self.pending_action == "status_username":
            if self._is_farewell(message):
                self._cancel_pending_request(reason="USER_DECLINED")
                self._reset()
                return self._finish("Solicitud cancelada.")

            username = extract_username(message) or message.strip()

            if not self._looks_like_username(username):
                return "¿Cuál es tu usuario de red?"

            return self._return_status(username)

        intent = detect_intent(message)
        self.awaiting_follow_up = False

        if intent in {"unlock", "password_reset", "status"}:
            username = extract_username(message)

            if username:
                if intent == "unlock":
                    return self._check_account(username)

                if intent == "password_reset":
                    return self._check_account(
                        username,
                        for_password_reset=True,
                    )

                return self._return_status(username)

        if self._is_farewell(message):
            self._reset()
            return self._farewell()

        if self._is_thanks(message):
            return self._thanks()

        if self._is_greeting(message):
            return self._greeting()

        faq_answer = answer_faq(message)

        if faq_answer:
            return self._finish(faq_answer)

        if intent == "unlock":
            self.pending_action = "unlock"
            self.pending_at = datetime.now(timezone.utc)

            return "Claro. ¿Cuál es tu usuario de red?"

        if intent == "password_reset":
            self.pending_action = "password_reset"
            self.pending_at = datetime.now(timezone.utc)

            return "Claro. ¿Cuál es tu usuario de red?"

        if intent == "status":
            self.pending_action = "status_username"
            self.pending_at = datetime.now(timezone.utc)

            return "¿Cuál es tu usuario de red?"

        if self._is_affirmative(message):
            return "¡Perfecto! Cuéntame, ¿qué necesitas?"

        return (
            "Con gusto. Puedo ayudarte con el desbloqueo de cuentas, "
            "el restablecimiento de contraseña o la consulta de estado. "
            "Indícame qué necesitas y, si corresponde, tu usuario de red."
        )

    def _check_account(self, username: str, for_password_reset: bool = False) -> str:
        audit_action = "PASSWORD_RESET" if for_password_reset else "UNLOCK"

        try:
            user = get_user(username)

        except ValueError:
            write_audit(
                session_id=self.session_id,
                requester_id=self.requester_id,
                action=audit_action,
                username=username,
                result="REJECTED",
                reason="INVALID_USERNAME",
            )

            return (
                "El usuario de red indicado no tiene "
                "un formato válido."
            )

        except Exception:
            write_audit(
                session_id=self.session_id,
                requester_id=self.requester_id,
                action=audit_action,
                username=username,
                result="ERROR",
                reason="AD_QUERY_ERROR",
            )

            return (
                f"No pude consultar el usuario '{username}' "
                "en Active Directory."
            )

        if user is None:
            write_audit(
                session_id=self.session_id,
                requester_id=self.requester_id,
                action=audit_action,
                username=username,
                result="NOT_FOUND",
                reason="USER_NOT_FOUND",
            )

            self._reset()

            return self._finish(
                f"No encontré el usuario '{username}' "
                "en Active Directory."
            )

        if for_password_reset:
            if not user.get("enabled"):
                self._reset()
                return self._finish(
                    f"La cuenta '{username}' está deshabilitada. "
                    "No puedo restablecer contraseña de una cuenta deshabilitada."
                )

            self.pending_action = "password_reset"
            self.pending_username = user["username"]
            self.pending_at = datetime.now(timezone.utc)

            return (
                f"La cuenta '{user['username']}' existe. "
                "¿Deseas solicitar el restablecimiento de contraseña? Responde sí o no."
            )

        if not user.get("enabled"):
            write_audit(
                session_id=self.session_id,
                requester_id=self.requester_id,
                action="UNLOCK",
                username=username,
                result="REJECTED",
                reason="ACCOUNT_DISABLED",
            )

            self._reset()

            return self._finish(
                f"La cuenta '{username}' está deshabilitada. "
                "No puedo desbloquear una cuenta deshabilitada."
            )

        if not user.get("locked_out"):
            write_audit(
                session_id=self.session_id,
                requester_id=self.requester_id,
                action="UNLOCK",
                username=username,
                result="NOT_REQUIRED",
                reason="ACCOUNT_NOT_LOCKED",
            )

            self._reset()

            return self._finish(
                f"La cuenta '{username}' no está bloqueada actualmente."
            )

        self.pending_action = "unlock"
        self.pending_username = user["username"]
        self.pending_at = datetime.now(timezone.utc)

        return (
            f"La cuenta '{user['username']}' está bloqueada. "
            "¿Deseas solicitar el desbloqueo? Responde sí o no."
        )

    def _handle_confirmation(self, message: str) -> str:
        text = _normalize_text(message)

        if text in _CONFIRMATION_YES_PHRASES:
            username = self.pending_username

            if not username:
                write_audit(
                    session_id=self.session_id,
                    requester_id=self.requester_id,
                    action="UNLOCK_REQUEST",
                    username=None,
                    result="ERROR",
                    reason="NO_PENDING_REQUEST",
                )

                self._reset()

                return self._finish(
                    "No tengo una solicitud de desbloqueo pendiente."
                )

            db = SessionLocal()

            try:
                service = ApprovalService(db)

                requester_id = self.requester_id or "UNKNOWN"

                graph_access_token = None

                try:
                    token_result = acquire_approval_token()
                except Exception:
                    token_result = None

                if token_result:
                    graph_access_token = token_result.get(
                        "access_token"
                    )

                conversation_id = (
                    self.session_id.split("teams:", 1)[1]
                    if self.session_id.startswith("teams:")
                    else None
                )

                conversation_meta = None

                if self.requester_id:
                    from app.services.conversation_store import (
                        get_conversation,
                    )

                    conversation_meta = get_conversation(
                        self.requester_id
                    )

                approval = service.create_request(
                    requester_id=requester_id,
                    action=(
                        "UNLOCK_ACCOUNT"
                        if self.pending_action == "unlock"
                        else "PASSWORD_RESET"
                    ),
                    requester_name=self.requester_name,
                    conversation_id=conversation_id,
                    conversation_service_url=(
                        conversation_meta.get("service_url")
                        if conversation_meta
                        else None
                    ),
                    ad_username=username,
                    reason=(
                        "Solicitud de desbloqueo de cuenta bloqueada."
                        if self.pending_action == "unlock"
                        else "Solicitud de restablecimiento de contraseña."
                    ),
                    graph_access_token=graph_access_token,
                )

            except RuntimeError:
                was_unlock = self.pending_action == "unlock"

                write_audit(
                    session_id=self.session_id,
                    requester_id=self.requester_id,
                    action=(
                        "UNLOCK_REQUEST"
                        if was_unlock
                        else "PASSWORD_RESET_REQUEST"
                    ),
                    username=username,
                    result="ERROR",
                    reason=(
                        "GRAPH_APPROVAL_CREATION_ERROR"
                    ),
                )

                self._reset()

                if was_unlock:
                    return self._finish(
                        "No fue posible crear la aprobación en Microsoft "
                        "Teams para el desbloqueo. Intenta nuevamente "
                        "más tarde."
                    )

                return self._finish(
                    "No fue posible crear la aprobación en Microsoft "
                    "Teams para restablecer la contraseña. Intenta "
                    "nuevamente más tarde."
                )

            except Exception:
                was_unlock = self.pending_action == "unlock"

                write_audit(
                    session_id=self.session_id,
                    requester_id=self.requester_id,
                    action=(
                        "UNLOCK_REQUEST"
                        if was_unlock
                        else "PASSWORD_RESET_REQUEST"
                    ),
                    username=username,
                    result="ERROR",
                    reason="APPROVAL_REQUEST_CREATION_ERROR",
                )

                self._reset()

                if was_unlock:
                    return self._finish(
                        "No fue posible registrar la solicitud de "
                        "desbloqueo. Intenta nuevamente."
                    )

                return self._finish(
                    "No fue posible registrar la solicitud de "
                    "restablecimiento de contraseña. "
                    "Intenta nuevamente."
                )

            finally:
                db.close()

            write_audit(
                session_id=self.session_id,
                requester_id=self.requester_id,
                action=(
                    "UNLOCK_REQUEST"
                    if self.pending_action == "unlock"
                    else "PASSWORD_RESET_REQUEST"
                ),
                username=username,
                result=approval.status,
                reason=f"APPROVAL_REQUEST_{approval.id}",
            )

            was_unlock = self.pending_action == "unlock"

            self._reset()

            # Restablecimiento inmediato (fallback cuando no fue
            # posible crear la aprobación en Teams): se confirma
            # a la usuario con la contraseña temporal.
            # La aprobación es obligatoria, por lo que este bloque
            # ya no debería alcanzarse para PASSWORD_RESET.
            if approval.status == "COMPLETED" and not was_unlock:
                temp_password = approval.__dict__.get(
                    "temp_password"
                )

                message = (
                    f"La contraseña de '{username}' fue "
                    f"restablecida correctamente "
                    f"(solicitud #{approval.id})."
                )

                if temp_password:
                    message += (
                        f" Contraseña temporal: \"{temp_password}\". "
                        "Debe cambiarla al iniciar sesión."
                    )

                return self._finish(message)

            if was_unlock:
                return self._finish(
                    f"La solicitud de desbloqueo de la cuenta "
                    f"'{username}' fue enviada a Mesa de Ayuda. "
                    f"Número de solicitud: {approval.id}. "
                    "Quedará pendiente de aprobación. "
                    "Te avisaré cuando sea resuelta."
                )

            return self._finish(
                f"La solicitud de restablecimiento de contraseña de la cuenta "
                f"'{username}' fue enviada a Mesa de Ayuda. "
                f"Número de solicitud: {approval.id}. "
                "Quedará pendiente de aprobación. "
                "Te avisaré con la contraseña temporal cuando "
                "sea aprobada."
            )

        if text in _CONFIRMATION_NO_PHRASES:
            username = self.pending_username

            write_audit(
                session_id=self.session_id,
                requester_id=self.requester_id,
                action=(
                    "UNLOCK_REQUEST"
                    if self.pending_action == "unlock"
                    else "PASSWORD_RESET_REQUEST"
                ),
                username=username,
                result="CANCELLED",
                reason="USER_DECLINED",
            )

            self._reset()

            return self._finish("Solicitud cancelada.")

        if self.pending_action == "password_reset":
            return (
                "¿Deseas solicitar el restablecimiento de contraseña? Responde sí o no."
            )

        return (
            "La cuenta está bloqueada. "
            "¿Deseas solicitar el desbloqueo? Responde sí o no."
        )

    def _return_status(self, username: str) -> str:
        try:
            user = get_user(username)

        except ValueError:
            self._reset()
            return self._finish(
                "El usuario de red indicado no tiene un formato válido."
            )

        except Exception:
            self._reset()
            return self._finish(
                f"No pude consultar el usuario '{username}' en Active Directory."
            )

        if user is None:
            self._reset()
            return self._finish(
                f"No encontré el usuario '{username}' en Active Directory."
            )

        estado = "habilitada" if user.get("enabled") else "deshabilitada"
        bloqueada = "sí" if user.get("locked_out") else "no"
        expirada = "sí" if user.get("password_expired") else "no"

        self._reset()

        return self._finish(
            f"Estado de la cuenta '{user['username']}':\n"
            f"- Habilitada: {estado}\n"
            f"- Bloqueada: {bloqueada}\n"
            f"- Contraseña expirada: {expirada}\n"
            f"- Último cambio de contraseña: {user.get('password_last_set') or 'desconocido'}"
        )

    def _finish(self, message: str) -> str:
        """Añade la pregunta de seguimiento a una respuesta final."""
        self.awaiting_follow_up = True
        return f"{message}\n\n{FOLLOW_UP_QUESTION}"

    def _first_name(self) -> str:
        if not self.requester_name:
            return ""

        first = self.requester_name.strip().split()[0]
        return first.title() if first else ""

    def _greeting(self) -> str:
        self.awaiting_follow_up = False
        first_name = self._first_name()
        name = f", {first_name}" if first_name else ""

        return (
            f"¡Hola{name}! 👋 Soy Helios, tu asistente de soporte "
            "de Mesa de Ayuda.\n\n"
            "Puedo ayudarte a:\n"
            "• Desbloquear una cuenta de Active Directory.\n"
            "• Restablecer la contraseña de una cuenta.\n"
            "• Consultar el estado de una cuenta.\n\n"
            "¿En qué puedo ayudarte hoy?"
        )

    def _farewell(self) -> str:
        self.awaiting_follow_up = False
        first_name = self._first_name()
        name = f", {first_name}" if first_name else ""

        return (
            f"¡Hasta pronto{name}! 👋 Fue un gusto ayudarte. "
            "Que tengas un excelente día.\n\n"
            "Si necesitas algo más, aquí estaré."
        )

    def _thanks(self) -> str:
        self.awaiting_follow_up = True
        first_name = self._first_name()
        name = f", {first_name}" if first_name else ""

        return f"¡Con mucho gusto{name}! 😊\n\n{FOLLOW_UP_QUESTION}"

    def _cancel_pending_request(self, reason: str) -> None:
        action = (
            "PASSWORD_RESET_REQUEST"
            if self.pending_action == "password_reset"
            else (
                "UNLOCK_REQUEST"
                if self.pending_action == "unlock"
                else "STATUS"
            )
        )

        write_audit(
            session_id=self.session_id,
            requester_id=self.requester_id,
            action=action,
            username=self.pending_username,
            result="CANCELLED",
            reason=reason,
        )

    @staticmethod
    def _is_greeting(message: str) -> bool:
        return _normalize_text(message) in _GREETING_PHRASES

    @staticmethod
    def _is_thanks(message: str) -> bool:
        return _normalize_text(message) in _THANKS_PHRASES

    @staticmethod
    def _is_farewell(message: str) -> bool:
        return _normalize_text(message) in _FAREWELL_PHRASES

    @staticmethod
    def _is_explicit_farewell(message: str) -> bool:
        return (
            _normalize_text(message) in _EXPLICIT_FAREWELL_PHRASES
        )

    @staticmethod
    def _is_affirmative(message: str) -> bool:
        return _normalize_text(message) in _AFFIRMATIVE_PHRASES

    def _is_pending_expired(self) -> bool:
        if self.pending_at is None:
            return True

        expiration = self.pending_at + timedelta(
            minutes=CONFIRMATION_TIMEOUT_MINUTES
        )

        return datetime.now(timezone.utc) >= expiration

    @staticmethod
    def _looks_like_username(message: str) -> bool:
        message = message.strip()

        if not message or " " in message:
            return False

        # Palabras vacías ("si", "no", "cuenta"...) jamás son usuario.
        if is_stopword(message):
            return False

        if len(message) < 3 or len(message) > 64:
            return False

        return (
            message.replace("-", "")
            .replace("_", "")
            .isalnum()
        )

    def _reset(self):
        self.pending_action = None
        self.pending_username = None
        self.pending_at = None


