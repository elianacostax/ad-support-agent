"""Preguntas frecuentes básicas de Mesa de Ayuda."""
import re
import unicodedata


FAQ_ENTRIES = [
    {
        "id": "cuenta_bloqueada",
        "title": "Cuenta bloqueada",
        "question_only": True,
        "keywords": [
            "cuenta bloqueada",
            "cuenta esta bloqueada",
            "cuenta esta bloqueado",
            "usuario bloqueado",
            "usuario esta bloqueado",
            "me bloquearon la cuenta",
            "cuenta se bloqueo",
            "por que se bloquea mi cuenta",
            "como desbloquear la cuenta",
            "como desbloqueo mi cuenta",
            "como se desbloquea una cuenta",
            "no puedo iniciar sesion en windows",
            "no puedo entrar a windows",
        ],
        "answer": (
            "Una cuenta se bloquea normalmente después de varios intentos "
            "de inicio de sesión fallidos.\n\n"
            "Para solicitar el desbloqueo desde aquí, escribe:\n"
            "`desbloquear la cuenta <usuario>`\n\n"
            "Te pediré confirmación y la solicitud pasará a aprobación de "
            "Mesa de Ayuda."
        ),
    },
    {
        "id": "contrasena",
        "title": "Contraseña",
        "question_only": True,
        "keywords": [
            "cambiar mi contrasena",
            "cambiar la contrasena",
            "como cambio mi contrasena",
            "como cambiar mi contrasena",
            "restablecer mi contrasena",
            "restablecer contrasena",
            "contrasena olvidada",
            "olvide mi contrasena",
            "contrasena vencida",
            "contrasena expirada",
            "contrasena esta vencida",
            "contrasena esta expirada",
            "mi contrasena expiro",
            "mi contrasena vencio",
            "cuando expira mi contrasena",
            "politica de contrasenas",
        ],
        "answer": (
            "Puedes cambiar tu contraseña desde Windows con "
            "`Ctrl + Alt + Supr` → **Cambiar contraseña**.\n\n"
            "Si tu contraseña ya expiró o no puedes iniciar sesión, escríbeme:\n"
            "`restablecer contraseña de <usuario>`\n\n"
            "La solicitud quedará pendiente de aprobación y recibirás una "
            "contraseña temporal."
        ),
    },
    {
        "id": "estado_cuenta",
        "title": "Estado de cuenta",
        "question_only": True,
        "keywords": [
            "como consultar el estado de mi cuenta",
            "como consulto el estado de mi cuenta",
            "como ver el estado de mi cuenta",
            "como veo el estado de mi cuenta",
            "estado de mi cuenta",
        ],
        "answer": (
            "Puedo consultar si una cuenta está habilitada, bloqueada o con "
            "contraseña expirada.\n\n"
            "Escríbeme:\n"
            "`estado de la cuenta <usuario>`"
        ),
    },
    {
        "id": "vpn",
        "title": "VPN y acceso remoto",
        "keywords": [
            "vpn",
            "conexion remota",
            "acceso remoto",
            "trabajar desde casa",
            "cliente vpn",
            "vpn no conecta",
            "vpn no funciona",
            "no puedo conectarme a la vpn",
            "no me conecta la vpn",
        ],
        "answer": (
            "Para problemas con la VPN:\n"
            "1. Verifica que tengas conexión a internet.\n"
            "2. Abre el cliente de VPN corporativo e inicia sesión con tus "
            "credenciales de red.\n"
            "3. Completa la verificación adicional si el cliente la solicita.\n"
            "4. Reconecta la VPN y prueba nuevamente.\n\n"
            "Si ves un mensaje de error, envíamelo junto con el paso en el que "
            "ocurre."
        ),
    },
    {
        "id": "teams",
        "title": "Microsoft Teams",
        "keywords": [
            "microsoft teams",
            "teams no abre",
            "teams no funciona",
            "teams no inicia",
            "teams sin audio",
            "teams no tiene audio",
            "teams sin microfono",
            "teams no me escuchan",
            "teams no me suena",
            "problema con teams",
            "teams no carga",
            "teams no responde",
            "no puedo entrar a teams",
            "no puedo abrir teams",
        ],
        "answer": (
            "Si Microsoft Teams presenta problemas:\n"
            "1. Cierra Teams por completo y vuelve a abrirlo.\n"
            "2. Revisa que el micrófono, audífonos y cámara correctos estén "
            "seleccionados en Configuración → Dispositivos.\n"
            "3. Cierra sesión y vuelve a iniciar sesión.\n"
            "4. Actualiza Teams y reinicia el equipo.\n\n"
            "Si el problema continúa, indica si ocurre con todas las reuniones "
            "o solo con una en particular."
        ),
    },
    {
        "id": "outlook",
        "title": "Correo y Outlook",
        "keywords": [
            "outlook",
            "correo",
            "email",
            "no recibo correos",
            "no recibo correo",
            "no me llegan correos",
            "no me llega correo",
            "no puedo enviar correo",
            "no puedo enviar correos",
            "correo no funciona",
            "outlook no abre",
            "outlook no funciona",
            "no puedo entrar a outlook",
            "no puedo abrir outlook",
            "buzon lleno",
            "bandeja de entrada",
            "correo no sincroniza",
        ],
        "answer": (
            "Para problemas de correo u Outlook:\n"
            "1. Verifica tu conexión a la red o VPN.\n"
            "2. En Outlook usa Enviar/Recibir → Enviar/Recibir todo.\n"
            "3. Prueba ingresar al correo desde el navegador.\n"
            "4. Cierra y abre Outlook; si sigue fallando, reinicia el equipo.\n\n"
            "Si la bandeja está llena, elimina o archiva correos antiguos y "
            "elementos de Enviados. Si persiste, compárteme el mensaje de error."
        ),
    },
    {
        "id": "impresora",
        "title": "Impresoras",
        "keywords": [
            "impresora",
            "imprimir",
            "no imprime",
            "no puedo imprimir",
            "impresora no imprime",
            "impresora no funciona",
            "cola de impresion",
            "escanear",
            "escaner",
        ],
        "answer": (
            "Para problemas con impresora o escáner:\n"
            "1. Verifica que el equipo esté encendido y conectado a la red o USB.\n"
            "2. Confirma que esté seleccionada como impresora predeterminada.\n"
            "3. Abre la cola de impresión y cancela los trabajos pendientes.\n"
            "4. Reinicia la impresora y vuelve a intentar.\n\n"
            "Si sigue sin imprimir, compárteme el nombre de la impresora y el "
            "mensaje que aparece en pantalla."
        ),
    },
    {
        "id": "red",
        "title": "Red, Wi-Fi e internet",
        "keywords": [
            "wifi",
            "wi fi",
            "sin internet",
            "no tengo internet",
            "no hay internet",
            "no tengo red",
            "no hay red",
            "no me funciona el internet",
            "wifi no funciona",
            "no me conecta el wifi",
            "red lenta",
            "internet lento",
            "cable de red",
            "sin conexion a internet",
            "problema de red",
        ],
        "answer": (
            "Para problemas de red o Wi-Fi:\n"
            "1. Verifica si otros equipos o dispositivos tienen conexión.\n"
            "2. Desconecta y vuelve a conectar el Wi-Fi o el cable de red.\n"
            "3. Si estás en remoto, confirma que la VPN esté conectada.\n"
            "4. Reinicia el equipo y vuelve a intentar.\n\n"
            "Si el problema continúa, indica si sucede en la oficina, en casa "
            "o solo con una aplicación específica."
        ),
    },
    {
        "id": "equipo_lento",
        "title": "Equipo lento",
        "keywords": [
            "computador lento",
            "computador esta lento",
            "computador esta muy lento",
            "equipo lento",
            "equipo esta lento",
            "equipo esta muy lento",
            "pc lento",
            "pc esta lento",
            "pc esta lenta",
            "portatil lento",
            "portatil esta lento",
            "se cuelga",
            "se congela",
            "computador se reinicia",
            "equipo se reinicia",
            "disco lleno",
            "poco espacio",
            "memoria llena",
        ],
        "answer": (
            "Si el equipo está lento, se congela o se reinicia:\n"
            "1. Guarda tu trabajo y reinicia el equipo.\n"
            "2. Cierra las aplicaciones que no estés usando.\n"
            "3. Revisa el espacio libre en disco y elimina archivos temporales.\n"
            "4. Instala las actualizaciones pendientes.\n\n"
            "Si el equipo se reinicia solo o sigue muy lento, indica desde "
            "cuándo ocurre y si aparece algún mensaje de error."
        ),
    },
    {
        "id": "carpetas_compartidas",
        "title": "Carpetas compartidas",
        "keywords": [
            "carpeta compartida",
            "carpetas compartidas",
            "unidad de red",
            "no veo la carpeta",
            "no puedo abrir la carpeta",
            "no puedo entrar a la carpeta",
            "carpeta no abre",
            "no puedo acceder a la carpeta",
            "acceso denegado",
            "permiso de archivo",
            "permisos de carpeta",
        ],
        "answer": (
            "Para problemas de acceso a carpetas compartidas:\n"
            "1. Verifica que estés conectado a la red o VPN.\n"
            "2. Desconecta y vuelve a conectar la unidad de red.\n"
            "3. Revisa si el acceso funciona desde el Explorador de archivos.\n\n"
            "Si aparece `Acceso denegado`, compárteme la ruta de la carpeta y "
            "el usuario que necesita el permiso."
        ),
    },
    {
        "id": "software",
        "title": "Aplicaciones y software",
        "keywords": [
            "instalar programa",
            "instalar software",
            "instalar aplicacion",
            "office no abre",
            "office no funciona",
            "excel no abre",
            "excel no funciona",
            "word no abre",
            "word no funciona",
            "aplicacion no abre",
            "actualizar office",
            "reparar office",
        ],
        "answer": (
            "Para aplicaciones como Office:\n"
            "1. Cierra la aplicación y vuelve a abrirla.\n"
            "2. Reinicia el equipo.\n"
            "3. Si Office falla, intenta repararlo desde Panel de control → "
            "Programas → Cambiar → Reparar.\n\n"
            "Para instalar software no autorizado o que no tienes disponible, "
            "indícame el nombre del programa y la justificación para revisarlo."
        ),
    },
]


def _normalize(message: str) -> str:
    normalized = unicodedata.normalize("NFKD", message)
    normalized = "".join(
        char for char in normalized if not unicodedata.combining(char)
    )
    normalized = normalized.casefold()
    return re.sub(r"[^a-z0-9]+", " ", normalized).strip()


def _is_question_like(message: str) -> bool:
    original = message.strip()
    text = _normalize(message)

    if original.startswith("¿") or original.endswith("?"):
        return True

    question_starters = (
        "como ",
        "que hago",
        "que debo",
        "por que ",
        "porque ",
        "cuando ",
        "donde ",
        "cual ",
        "me pueden ",
        "pueden ",
        "puedes ",
        "podrias ",
        "necesito saber",
        "quisiera saber",
        "sabes ",
        # Descripción de un problema, no una orden directa.
        "ayuda con",
        "ayudame con",
        "tengo un problema",
        "tengo problema",
        "no puedo ",
        "no me ",
        "no funciona",
        "no tengo ",
        "no hay ",
        "me bloquearon",
        "olvide ",
        "mi ",
    )
    return text.startswith(question_starters)


def find_faq(message: str):
    """Devuelve la entrada FAQ más relevante para el mensaje, o None."""
    text = _normalize(message)

    if not text:
        return None

    best_entry = None
    best_score = 0

    for entry in FAQ_ENTRIES:
        if entry.get("question_only") and not _is_question_like(message):
            continue

        score = 0

        for keyword in entry["keywords"]:
            normalized_keyword = _normalize(keyword)

            if not normalized_keyword:
                continue

            pattern = rf"(?<![a-z0-9]){re.escape(normalized_keyword)}(?![a-z0-9])"

            if re.search(pattern, text):
                # Las frases más largas son más específicas.
                score += len(normalized_keyword.split()) * 2

        if score > best_score:
            best_score = score
            best_entry = entry

    return best_entry


def answer_faq(message: str) -> str | None:
    entry = find_faq(message)
    return entry["answer"] if entry else None
