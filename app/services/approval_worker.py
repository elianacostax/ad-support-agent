import asyncio
import logging
from threading import Lock

from app.db.database import SessionLocal
from app.services.active_directory import TEMP_PASSWORD
from app.services.approval_service import (
    MAX_NOTIFICATION_ATTEMPTS,
    ApprovalService,
)
from app.services.audit import write_audit
from app.services.conversation_store import get_conversation
from app.services.microsoft_auth import acquire_approval_token

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 15
FOLLOW_UP_SUFFIX = "\n\n¿Necesitas algo más?"

# Serializa envío + registro por solicitud para que API y worker no
# manden dos veces la misma notificación si procesan la fila a la vez.
_NOTIFICATION_LOCKS: dict[int, Lock] = {}
_NOTIFICATION_LOCKS_GUARD = Lock()


def _notification_lock(request_id: int) -> Lock:
    with _NOTIFICATION_LOCKS_GUARD:
        return _NOTIFICATION_LOCKS.setdefault(request_id, Lock())


def _notify_requester(
    requester_id: str | None,
    message: str,
    conversation_id: str | None = None,
    conversation_service_url: str | None = None,
) -> bool:
    if not requester_id:
        return False

    if not conversation_id:
        meta = get_conversation(requester_id)

        if meta:
            conversation_id = meta.get("conversation_id")
            conversation_service_url = (
                meta.get("service_url")
            )

    if not conversation_id:
        logger.warning(
            "No hay conversación Teams registrada para %s.",
            requester_id,
        )

        print(
            f"[APPROVAL WORKER] No hay conversación registrada "
            f"para {requester_id}.",
            flush=True,
        )

        return False

    try:
        import sys

        # Cuando el proceso arranca con `python -m app.main`, el código
        # real (teams_app y _MAIN_LOOP) se ejecuta en `__main__`.
        # Importar `app.main` crearía una SEGUNDA instancia del módulo
        # con _MAIN_LOOP=None, lo que obliga al fallback asyncio.run
        # que rompe las conexiones httpx al cerrar el loop.
        main_module = sys.modules.get("__main__")

        if main_module is None or not hasattr(
            main_module, "teams_app"
        ):
            import app.main as main_module

        teams_app = main_module.teams_app
        main_loop = getattr(main_module, "_MAIN_LOOP", None)

        async def _send():
            # App.send construye el ConversationReference con el bot y
            # el service_url y reutiliza el cliente HTTP del SDK.
            await teams_app.send(
                conversation_id,
                message,
                service_url=conversation_service_url,
            )

        if main_loop is not None and not main_loop.is_closed():
            future = asyncio.run_coroutine_threadsafe(
                _send(),
                main_loop,
            )

            future.result(timeout=30)

        else:
            logger.warning(
                "Loop principal no disponible; se usa asyncio.run "
                "como último recurso para notificar."
            )

            asyncio.run(_send())

        print(
            f"[APPROVAL WORKER] Notificación enviada a "
            f"{conversation_id}.",
            flush=True,
        )

        return True

    except Exception:
        logger.exception(
            "No fue posible notificar al solicitante %s.",
            requester_id,
        )

        print(
            "[APPROVAL WORKER] ERROR enviando notificación "
            "al solicitante.",
            flush=True,
        )

        return False


def build_completion_message(approval) -> str:
    """
    Construye el mensaje final que recibe el solicitante,
    incluyendo la contraseña temporal cuando aplica.
    """
    temp_password = getattr(approval, "temp_password", None)

    if (
        approval.action == "PASSWORD_RESET"
        and approval.status == "COMPLETED"
        and temp_password
    ):
        return (
            f"Contraseña restablecida para "
            f"'{approval.ad_username}' "
            f"(solicitud #{approval.id}). "
            f"Contraseña temporal: \"{temp_password}\". "
            "Debe cambiarla al iniciar sesión."
            f"{FOLLOW_UP_SUFFIX}"
        )

    if approval.status == "FAILED":
        return (
            f"La solicitud #{approval.id} para "
            f"'{approval.ad_username}' no pudo completarse: "
            f"{approval.result}"
            f"{FOLLOW_UP_SUFFIX}"
        )

    return (
        f"Solicitud #{approval.id}: {approval.result}"
        f"{FOLLOW_UP_SUFFIX}"
    )


def build_rejection_message(approval) -> str:
    """Construye el mensaje de rechazo según el tipo de solicitud."""
    motivo = approval.approval_comments or "sin comentario"

    if approval.action == "PASSWORD_RESET":
        return (
            f"Tu solicitud de restablecimiento de contraseña "
            f"para '{approval.ad_username}' fue RECHAZADA. "
            f"Motivo: {motivo}."
            f"{FOLLOW_UP_SUFFIX}"
        )

    return (
        f"Tu solicitud de desbloqueo "
        f"para '{approval.ad_username}' fue RECHAZADA. "
        f"Motivo: {motivo}."
        f"{FOLLOW_UP_SUFFIX}"
    )


def _ensure_temp_password(approval) -> None:
    """
    Al reintentar una notificación fuera del proceso original se recupera
    la contraseña temporal fija (nunca se persiste en la BD).
    """
    if (
        approval.action == "PASSWORD_RESET"
        and approval.status == "COMPLETED"
        and not getattr(approval, "temp_password", None)
    ):
        approval.__dict__["temp_password"] = TEMP_PASSWORD


def notify_requester_result(approval) -> bool:
    """
    Notifica al solicitante el resultado final de su solicitud
    (ejecución o fallo), incluyendo la contraseña temporal.
    """
    _ensure_temp_password(approval)

    return _notify_requester(
        approval.requester_id,
        build_completion_message(approval),
        conversation_id=approval.conversation_id,
        conversation_service_url=(
            approval.conversation_service_url
        ),
    )


def notify_requester_rejection(approval) -> bool:
    """Notifica al solicitante que su solicitud fue rechazada."""
    return _notify_requester(
        approval.requester_id,
        build_rejection_message(approval),
        conversation_id=approval.conversation_id,
        conversation_service_url=(
            approval.conversation_service_url
        ),
    )


def _send_and_record(
    service: ApprovalService,
    approval,
    *,
    rejection: bool,
) -> bool:
    """Envía usando el estado más reciente de la fila y registra el intento."""
    try:
        if rejection:
            success = bool(
                notify_requester_rejection(approval)
            )
        else:
            success = bool(
                notify_requester_result(approval)
            )
    except Exception:
        logger.exception(
            "Error construyendo/enviando notificación de la solicitud #%s.",
            getattr(approval, "id", "?"),
        )
        success = False

    try:
        updated = service.record_notification_result(
            request_id=approval.id,
            success=success,
        )

        if (
            not success
            and updated.notification_attempts
            >= MAX_NOTIFICATION_ATTEMPTS
        ):
            logger.warning(
                "Se agotaron los reintentos de notificación para "
                "la solicitud #%s.",
                approval.id,
            )
    except Exception:
        logger.exception(
            "No fue posible registrar el intento de notificación "
            "de la solicitud #%s.",
            getattr(approval, "id", "?"),
        )

    return success


def _notify_and_record(
    service: ApprovalService,
    approval,
    *,
    rejection: bool,
) -> bool:
    """
    Envía la notificación y registra el intento de forma idempotente.

    Si la notificación ya se había enviado (p. ej. la API notificó justo
    antes que el worker), no se reenvía. Si falla, la solicitud queda
    pendiente para el reintento del siguiente ciclo.
    """
    with _notification_lock(approval.id):
        try:
            current = service.get_request(approval.id)
            service.db.refresh(current)
        except Exception:
            # Sin poder verificar notified_at no se envía: se prefiere
            # reintentar en el próximo ciclo antes que duplicar el aviso.
            logger.exception(
                "No fue posible verificar el estado de notificación "
                "de la solicitud #%s; se reintentará.",
                approval.id,
            )
            return False

        if getattr(current, "notified_at", None) is not None:
            return True

        return _send_and_record(
            service,
            current,
            rejection=rejection,
        )


def notify_result_and_record(
    service: ApprovalService,
    approval,
) -> bool:
    """Notifica el resultado final y registra el intento (API/worker)."""
    return _notify_and_record(
        service,
        approval,
        rejection=False,
    )


def notify_rejection_and_record(
    service: ApprovalService,
    approval,
) -> bool:
    """Notifica el rechazo y registra el intento (API/worker)."""
    return _notify_and_record(
        service,
        approval,
        rejection=True,
    )


def _retry_unnotified_notifications(
    service: ApprovalService,
) -> None:
    approvals = service.list_unnotified()

    if not approvals:
        return

    print(
        f"[APPROVAL WORKER] Notificaciones por reintentar: "
        f"{len(approvals)}",
        flush=True,
    )

    for approval in approvals:
        try:
            _notify_and_record(
                service,
                approval,
                rejection=(approval.status == "REJECTED"),
            )
        except Exception as exc:
            logger.exception(
                "Error reintentando notificación de la solicitud #%s.",
                approval.id,
            )
            print(
                f"[APPROVAL WORKER] ERROR reintentando notificación "
                f"de solicitud #{approval.id}: {exc}",
                flush=True,
            )


def _process_approval(
    service: ApprovalService,
    approval,
) -> None:
    """Sincroniza (si está PENDING), ejecuta si fue aprobada y notifica."""
    initial_status = approval.status

    if initial_status == "PENDING":
        try:
            token_result = acquire_approval_token()
        except Exception as exc:
            logger.exception(
                "No fue posible obtener token Graph para la solicitud #%s.",
                approval.id,
            )

            print(
                f"[APPROVAL WORKER] "
                f"Solicitud #{approval.id} omitida: "
                f"error obteniendo token Graph ({exc}).",
                flush=True,
            )

            return

        access_token = (
            token_result.get("access_token")
            if token_result
            else None
        )

        print(
            f"[APPROVAL WORKER] "
            f"Solicitud #{approval.id} | "
            f"token={'SI' if access_token else 'NO'}",
            flush=True,
        )

        if not access_token:
            logger.warning(
                "No hay token Graph disponible para la solicitud #%s.",
                approval.id,
            )

            print(
                f"[APPROVAL WORKER] "
                f"Solicitud #{approval.id} omitida: "
                f"no hay token Graph.",
                flush=True,
            )

            return

        print(
            f"[APPROVAL WORKER] "
            f"Consultando estado de Teams para solicitud #{approval.id}...",
            flush=True,
        )

        approval = service.sync_graph_approval(
            request_id=approval.id,
            graph_access_token=access_token,
        )

        print(
            f"[APPROVAL WORKER] "
            f"Solicitud #{approval.id} | "
            f"estado después de sincronizar={approval.status}",
            flush=True,
        )

        if approval.status == "REJECTED":
            is_password_reset = (
                approval.action == "PASSWORD_RESET"
            )

            write_audit(
                session_id=f"approval:{approval.id}",
                requester_id=approval.requester_id,
                action=(
                    "PASSWORD_RESET_REQUEST"
                    if is_password_reset
                    else "UNLOCK_REQUEST"
                ),
                username=approval.ad_username,
                result="REJECTED",
                reason=approval.approval_comments,
            )

            _notify_and_record(
                service,
                approval,
                rejection=True,
            )

            logger.info(
                "Solicitud #%s rechazada.",
                approval.id,
            )

            print(
                f"[APPROVAL WORKER] "
                f"Solicitud #{approval.id} rechazada.",
                flush=True,
            )

            return

        if approval.status != "APPROVED":
            print(
                f"[APPROVAL WORKER] "
                f"Solicitud #{approval.id} todavía pendiente.",
                flush=True,
            )

            return

    if initial_status != "APPROVED" and approval.status != "APPROVED":
        return

    is_password_reset = (
        approval.action == "PASSWORD_RESET"
    )

    logger.info(
        "Solicitud #%s aprobada. "
        "Ejecutando %s de %s.",
        approval.id,
        (
            "restablecimiento de contraseña"
            if is_password_reset
            else "desbloqueo"
        ),
        approval.ad_username,
    )

    print(
        f"[APPROVAL WORKER] "
        f"Solicitud #{approval.id} aprobada. "
        f"Ejecutando "
        f"{'restablecimiento de contraseña' if is_password_reset else 'desbloqueo'} "
        f"de {approval.ad_username}...",
        flush=True,
    )

    approval = service.execute_approved_request(
        request_id=approval.id,
    )

    write_audit(
        session_id=f"approval:{approval.id}",
        requester_id=approval.requester_id,
        action=approval.action,
        username=approval.ad_username,
        result=approval.status,
        reason=approval.result,
    )

    _notify_and_record(
        service,
        approval,
        rejection=False,
    )

    logger.info(
        "Solicitud #%s finalizada con estado %s.",
        approval.id,
        approval.status,
    )

    print(
        f"[APPROVAL WORKER] "
        f"Solicitud #{approval.id} finalizada | "
        f"estado={approval.status} | "
        f"resultado={approval.result}",
        flush=True,
    )


def process_pending_approvals() -> None:
    db = SessionLocal()

    try:
        service = ApprovalService(db)

        # Primero se reintentan notificaciones pendientes de ciclos
        # anteriores; las que fallen en este ciclo se reintentarán en el
        # siguiente.
        _retry_unnotified_notifications(service)

        approvals = service.list_pending_for_worker()

        print(
            f"[APPROVAL WORKER] Solicitudes PENDING/APPROVED por revisar: "
            f"{len(approvals)}",
            flush=True,
        )

        for approval in approvals:
            print(
                f"[APPROVAL WORKER] "
                f"Solicitud #{approval.id} | "
                f"estado={approval.status} | "
                f"usuario={approval.ad_username} | "
                f"graph_id={approval.graph_approval_id} | "
                f"requester={approval.requester_id}",
                flush=True,
            )

            if not approval.graph_approval_id:
                logger.warning(
                    "Solicitud #%s no tiene graph_approval_id. Se omite.",
                    approval.id,
                )

                print(
                    f"[APPROVAL WORKER] "
                    f"Solicitud #{approval.id} omitida: "
                    f"no tiene graph_approval_id.",
                    flush=True,
                )

                continue

            try:
                _process_approval(service, approval)
            except Exception as exc:
                logger.exception(
                    "Error procesando la solicitud #%s.",
                    approval.id,
                )

                print(
                    f"[APPROVAL WORKER] "
                    f"ERROR procesando solicitud #{approval.id}: {exc}",
                    flush=True,
                )

    finally:
        db.close()


async def approval_worker() -> None:
    print(
        f"[APPROVAL WORKER] Worker iniciado. "
        f"Intervalo: {POLL_INTERVAL_SECONDS} segundos.",
        flush=True,
    )

    while True:
        try:
            print(
                "[APPROVAL WORKER] Revisando solicitudes pendientes...",
                flush=True,
            )

            await asyncio.to_thread(
                process_pending_approvals
            )

            print(
                "[APPROVAL WORKER] Revisión terminada.",
                flush=True,
            )

        except asyncio.CancelledError:
            print(
                "[APPROVAL WORKER] Worker detenido.",
                flush=True,
            )
            raise

        except Exception as exc:
            logger.exception(
                "Error general en approval worker."
            )

            print(
                f"[APPROVAL WORKER] ERROR GENERAL: {exc}",
                flush=True,
            )

        await asyncio.sleep(
            POLL_INTERVAL_SECONDS
        )