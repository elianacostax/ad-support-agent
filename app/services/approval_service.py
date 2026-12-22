from datetime import datetime, timezone
from threading import Lock

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app.models.approval_request import ApprovalRequest
from app.services.active_directory import get_user, reset_user_password, unlock_user
from app.services.teams_approval_service import TeamsApprovalService

# Tras este número de fallos de notificación se deja de reintentar para no
# consultar indefinidamente una conversación inválida/eliminada de Teams.
MAX_NOTIFICATION_ATTEMPTS = 5

_EXECUTION_LOCKS: dict[int, Lock] = {}
_EXECUTION_LOCKS_GUARD = Lock()


def _execution_lock(request_id: int) -> Lock:
    """Serializa la ejecución de una misma solicitud (API vs worker)."""
    with _EXECUTION_LOCKS_GUARD:
        return _EXECUTION_LOCKS.setdefault(request_id, Lock())


class ApprovalService:
    def __init__(self, db: Session):
        self.db = db

    def create_request(
        self,
        *,
        requester_id: str,
        ad_username: str,
        reason: str | None = None,
        graph_access_token: str | None = None,
        requester_name: str | None = None,
        conversation_id: str | None = None,
        conversation_service_url: str | None = None,
        action: str = "UNLOCK_ACCOUNT",
    ) -> ApprovalRequest:
        approval = ApprovalRequest(
            requester_id=requester_id,
            conversation_id=conversation_id,
            conversation_service_url=conversation_service_url,
            ad_username=ad_username,
            action=action,
            status="PENDING",
            reason=reason,
        )

        self.db.add(approval)
        self.db.commit()
        self.db.refresh(approval)

        if not graph_access_token:
            return self._handle_creation_failure(
                approval=approval,
                action=action,
                ad_username=ad_username,
                error=RuntimeError(
                    "No hay un token Graph disponible para crear "
                    "la aprobación."
                ),
            )

        try:
            teams_approval = TeamsApprovalService(graph_access_token)

            graph_approval_id = teams_approval.create_unlock_approval(
                ad_username=ad_username,
                requester_id=requester_id,
                requester_name=requester_name,
                request_id=approval.id,
                action=action,
            )

            approval.graph_approval_id = graph_approval_id

            self.db.commit()
            self.db.refresh(approval)

        except Exception as exc:
            return self._handle_creation_failure(
                approval=approval,
                action=action,
                ad_username=ad_username,
                error=exc,
            )

        return approval

    def _handle_creation_failure(
        self,
        *,
        approval: ApprovalRequest,
        action: str,
        ad_username: str,
        error: Exception,
    ) -> ApprovalRequest:
        """
        Maneja el fallo al crear la aprobación en Teams.

        - Para PASSWORD_RESET se intenta, como último recurso,
          restablecer la contraseña directamente en AD y se
          devuelve la solicitud COMPLETED con la contraseña
          temporal.
        - Para UNLOCK_ACCOUNT NO se ejecuta ninguna acción sobre
          AD: la solicitud queda FAILED.
        """
        fallback_error: Exception | None = None

        if action == "PASSWORD_RESET":
            try:
                reset_result = reset_user_password(ad_username)

                if reset_result.get("reset"):
                    approval.status = "COMPLETED"
                    approval.result = (
                        f"Se restableció la contraseña de "
                        f"'{ad_username}'. Debe cambiarla al "
                        f"iniciar sesión."
                    )
                    approval.completed_at = datetime.now(
                        timezone.utc
                    )

                    self.db.commit()
                    self.db.refresh(approval)

                    approval.__dict__["temp_password"] = (
                        reset_result.get("temp_password")
                    )

                    return approval

                fallback_error = RuntimeError(
                    reset_result.get(
                        "reason",
                        "No fue posible restablecer la contraseña.",
                    )
                )

            except Exception as exc:
                fallback_error = exc

        approval.status = "FAILED"

        if fallback_error is not None:
            approval.result = (
                f"No fue posible crear la aprobación en Microsoft "
                f"Teams: {error}. El restablecimiento directo "
                f"también falló: {fallback_error}"
            )

            self.db.commit()
            self.db.refresh(approval)

            raise RuntimeError(
                "No fue posible crear la aprobación en Microsoft "
                "Teams ni restablecer la contraseña directamente."
            ) from error

        approval.result = (
            f"No fue posible crear la aprobación en Microsoft "
            f"Teams: {error}"
        )

        self.db.commit()
        self.db.refresh(approval)

        raise RuntimeError(
            "No fue posible crear la aprobación en Microsoft Teams."
        ) from error

        

    def get_request(
        self,
        request_id: int,
    ) -> ApprovalRequest:
        approval = self.db.get(
            ApprovalRequest,
            request_id,
        )

        if not approval:
            raise LookupError(
                f"No existe la solicitud #{request_id}."
            )

        return approval

    def list_pending(self) -> list[ApprovalRequest]:
        statement = (
            select(ApprovalRequest)
            .where(
                ApprovalRequest.status == "PENDING"
            )
            .order_by(
                ApprovalRequest.created_at.asc()
            )
        )

        return list(
            self.db.scalars(statement).all()
        )

    def list_pending_for_worker(self) -> list[ApprovalRequest]:
        """
        Solicitudes que el worker debe atender: las PENDING y también
        las APPROVED que quedarían colgadas si el proceso cae entre la
        aprobación y la ejecución en AD.
        """
        statement = (
            select(ApprovalRequest)
            .where(
                or_(
                    ApprovalRequest.status == "PENDING",
                    and_(
                        ApprovalRequest.status == "APPROVED",
                        ApprovalRequest.graph_approval_id.is_not(None),
                    ),
                )
            )
            .order_by(
                ApprovalRequest.created_at.asc()
            )
        )

        return list(
            self.db.scalars(statement).all()
        )

    def list_unnotified(self) -> list[ApprovalRequest]:
        """
        Solicitudes tramitadas vía aprobación de Teams cuya notificación
        al solicitante falló y aún puede reintentarse.

        Se excluyen las filas sin graph_approval_id (fallbacks directos
        al crear la solicitud) porque el agente ya respondió al usuario
        en la conversación.
        """
        statement = (
            select(ApprovalRequest)
            .where(
                ApprovalRequest.status.in_(
                    ("COMPLETED", "FAILED", "REJECTED")
                ),
                ApprovalRequest.notified_at.is_(None),
                ApprovalRequest.notification_attempts
                < MAX_NOTIFICATION_ATTEMPTS,
                ApprovalRequest.graph_approval_id.is_not(None),
            )
            .order_by(
                ApprovalRequest.updated_at.asc()
            )
        )

        return list(
            self.db.scalars(statement).all()
        )

    def record_notification_result(
        self,
        *,
        request_id: int,
        success: bool,
    ) -> ApprovalRequest:
        """
        Registra el resultado del envío proactivo para decidir si el worker
        debe reintentarlo en el siguiente ciclo.
        """
        approval = self.get_request(request_id)
        approval.notification_attempts = (
            (approval.notification_attempts or 0) + 1
        )

        if success:
            approval.notified_at = datetime.now(timezone.utc)

        self.db.commit()
        self.db.refresh(approval)

        return approval

    def approve_request(
        self,
        *,
        request_id: int,
        approved_by: str,
    ) -> ApprovalRequest:
        approval = self.get_request(request_id)

        if approval.status != "PENDING":
            raise ValueError(
                f"La solicitud #{request_id} no está pendiente."
            )

        # UPDATE condicional: si el worker sincronizó Graph a la vez,
        # no se pisa el estado ya resuelto.
        result = self.db.execute(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.id == request_id,
                ApprovalRequest.status == "PENDING",
            )
            .values(
                status="APPROVED",
                approved_by=approved_by,
                approved_at=datetime.now(timezone.utc),
            )
            .execution_options(synchronize_session=False)
        )

        if result.rowcount == 0:
            self.db.rollback()
            self.db.expire_all()

            return self._resolve_conflict(request_id)

        self.db.commit()
        self.db.expire_all()

        return self.get_request(request_id)

    def _resolve_conflict(self, request_id: int) -> ApprovalRequest:
        """Devuelve la fila o informa que ya no está pendiente."""
        approval = self.get_request(request_id)

        if approval.status != "PENDING":
            raise ValueError(
                f"La solicitud #{request_id} ya no está pendiente."
            )

        # La fila sigue PENDING pese al conflicto: se informa como
        # conflicto para que el cliente reintente.
        raise ValueError(
            f"No fue posible actualizar la solicitud #{request_id}."
        )

    def reject_request(
        self,
        *,
        request_id: int,
        rejected_by: str,
        reason: str | None = None,
    ) -> ApprovalRequest:
        approval = self.get_request(request_id)

        if approval.status != "PENDING":
            raise ValueError(
                f"La solicitud #{request_id} no está pendiente."
            )

        values = {
            "status": "REJECTED",
            "rejected_by": rejected_by,
            "rejected_at": datetime.now(timezone.utc),
        }

        if reason:
            values["approval_comments"] = reason

        result = self.db.execute(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.id == request_id,
                ApprovalRequest.status == "PENDING",
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )

        if result.rowcount == 0:
            self.db.rollback()
            self.db.expire_all()

            return self._resolve_conflict(request_id)

        self.db.commit()
        self.db.expire_all()

        return self.get_request(request_id)

    @staticmethod
    def _graph_datetime(value: str | None) -> datetime:
        if value:
            try:
                return datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
            except ValueError:
                pass

        return datetime.now(timezone.utc)

    def sync_graph_approval(
        self,
        *,
        request_id: int,
        graph_access_token: str,
    ) -> ApprovalRequest:
        approval = self.get_request(request_id)

        if not approval.graph_approval_id:
            raise ValueError(
                f"La solicitud #{request_id} no tiene "
                "un graph_approval_id."
            )

        # Solo las PENDING se sincronizan con Graph. Un estado local
        # APPROVED/REJECTED (API manual o sincronización previa) ya es
        # una decisión tomada y no debe sobrescribirse con una lectura
        # vieja o posterior de Graph.
        if approval.status != "PENDING":
            return approval

        graph_approval_id = approval.graph_approval_id

        # Libera la transacción de lectura antes de la llamada HTTP a
        # Graph para no retener un snapshot de SQLite mientras tanto.
        self.db.rollback()

        teams_approval = TeamsApprovalService(
            graph_access_token
        )

        result = teams_approval.get_approval_result(
            graph_approval_id
        )

        graph_status = result["status"]

        if graph_status not in {"APPROVED", "REJECTED"}:
            return approval

        created_at = self._graph_datetime(
            result.get("created_at")
        )

        if graph_status == "APPROVED":
            values = {
                "status": "APPROVED",
                "approved_by": result.get("approved_by"),
                "approval_comments": result.get("comments"),
                "approved_at": created_at,
            }
        else:
            values = {
                "status": "REJECTED",
                "rejected_by": result.get("approved_by"),
                "approval_comments": result.get("comments"),
                "rejected_at": created_at,
            }

        # Transición atómica PENDING -> estado de Graph. Si la API
        # aprobó/rechazó mientras se consultaba Graph, rowcount es 0 y
        # se conserva la decisión local.
        result_update = self.db.execute(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.id == request_id,
                ApprovalRequest.status == "PENDING",
            )
            .values(**values)
            .execution_options(synchronize_session=False)
        )

        if result_update.rowcount == 0:
            self.db.rollback()
            self.db.expire_all()

            return self.get_request(request_id)

        self.db.commit()
        self.db.expire_all()

        return self.get_request(request_id)

    def execute_approved_request(
        self,
        *,
        request_id: int,
    ) -> ApprovalRequest:
        # Evita doble ejecución si la API y el worker procesan la misma
        # solicitud al mismo tiempo (p. ej. doble reset de contraseña).
        with _execution_lock(request_id):
            self.db.expire_all()
            approval = self.get_request(request_id)

            # Si otra invocación (API/worker) ya ejecutó la solicitud,
            # se devuelve el resultado final sin volver a tocar AD.
            if approval.status in {"COMPLETED", "FAILED"}:
                return approval

            if approval.status != "APPROVED":
                raise ValueError(
                    f"La solicitud #{request_id} no está aprobada."
                )

            username = approval.ad_username

            try:
                user = get_user(username)
            except Exception as exc:
                approval.status = "FAILED"
                approval.result = (
                    f"No fue posible consultar el usuario '{username}' "
                    f"en Active Directory: {exc}"
                )
                self.db.commit()
                self.db.refresh(approval)
                return approval

            if not user:
                approval.status = "FAILED"
                approval.result = (
                    f"No existe el usuario de AD '{username}'."
                )
                self.db.commit()
                self.db.refresh(approval)
                return approval

            if not user.get("enabled", False):
                approval.status = "FAILED"
                approval.result = (
                    f"La cuenta '{username}' está deshabilitada."
                )
                self.db.commit()
                self.db.refresh(approval)
                return approval

            if approval.action == "PASSWORD_RESET":
                try:
                    reset_result = reset_user_password(username)

                    if not reset_result.get("reset"):
                        raise RuntimeError(
                            reset_result.get(
                                "reason",
                                "No fue posible restablecer la contraseña.",
                            )
                        )

                    approval.status = "COMPLETED"
                    approval.result = (
                        f"Se restableció la contraseña de "
                        f"'{username}'. Debe cambiarla al iniciar sesión."
                    )
                    approval.completed_at = datetime.now(
                        timezone.utc
                    )

                    self.db.commit()
                    self.db.refresh(approval)

                    approval.__dict__["temp_password"] = (
                        reset_result.get("temp_password")
                    )

                    return approval

                except Exception as exc:
                    approval.status = "FAILED"
                    approval.result = (
                        f"No fue posible restablecer la contraseña de "
                        f"'{username}': {exc}"
                    )

                    self.db.commit()
                    self.db.refresh(approval)

                    return approval

            if not user.get("locked_out", False):
                approval.status = "COMPLETED"
                approval.result = (
                    f"La cuenta '{username}' ya estaba "
                    "desbloqueada."
                )
                approval.completed_at = datetime.now(
                    timezone.utc
                )

                self.db.commit()
                self.db.refresh(approval)

                return approval

            try:
                unlock_result = unlock_user(username)

                if not unlock_result:
                    raise RuntimeError(
                        "Active Directory no confirmó "
                        "el desbloqueo."
                    )

                updated_user = get_user(username)

                if not updated_user:
                    raise RuntimeError(
                        "No fue posible verificar el usuario "
                        "después del desbloqueo."
                    )

                if updated_user.get("locked_out", False):
                    raise RuntimeError(
                        "La cuenta continúa bloqueada después "
                        "del intento de desbloqueo."
                    )

                approval.status = "COMPLETED"
                approval.result = (
                    f"La cuenta '{username}' fue "
                    "desbloqueada correctamente."
                )
                approval.completed_at = datetime.now(
                    timezone.utc
                )

            except Exception as exc:
                approval.status = "FAILED"
                approval.result = (
                    f"No fue posible desbloquear "
                    f"'{username}': {exc}"
                )

            self.db.commit()
            self.db.refresh(approval)

            return approval