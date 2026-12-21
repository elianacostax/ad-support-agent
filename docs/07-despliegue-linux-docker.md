# 07 — Despliegue en Linux con Docker

**Objetivo:** desplegar `ad-support-agent` en el servidor Ubuntu que ya tiene 2 aplicaciones con Docker, sin romperlas y reutilizando la red de contenedores existente.

> Estado: listo para desplegar. `active_directory.py` ya usa `ldap3` (sin PowerShell/RSAT), por lo que corre nativamente en Linux.

---

## 1. Opciones evaluadas

| Opción | Ventajas | Desventajas | Veredicto |
|--------|----------|-------------|-----------|
| **A) Dockerizar este proyecto** (recomendado) | Mismo patrón que las 2 apps existentes; aislamiento total; fácil de parar/borrar/actualizar; redes y volumes compartibles con Docker Compose. | Imagen extra (~150 MB). | ✅ **Elegida** |
| B) Instalar nativamente (venv + systemd + cron) | Sin overhead de contenedor. | Requiere instalar Python 3.14, ldap3, CA del DC, cron, gestionar dependencias a mano; no encaja con el estándar del servidor. | ❌ Descarte |

---

## 2. Requisitos previos en el servidor

1. **Docker y Docker Compose instalados** (ya lo están por las 2 apps existentes).
2. **Red Docker** compartida: si las otras apps usan una red personalizada (p. ej. `app-net`), agrégala a `docker-compose.yml` bajo `networks` o conecta el contenedor a ella con `docker network connect`.
3. **Puerto 3978 libre** (o cambiar el mapeo `3978:3978` en `docker-compose.yml`).
4. **Cuenta de servicio en AD** ya creada:
   - Usuario: `sittiad`
   - Contraseña: `S1tt1M3d3ll1n2025++`
   - Debe tener permisos de **lectura** y **desbloqueo** (`Reset password` delegado) sobre la OU de usuarios.
   - En `.env` se configura como `AD_BIND_USER=sittiad@unetrans.com.co`.
5. **CA del DC instalada** en el servidor (ver `docs/06-migracion-a-linux.md` §3.2), de lo contrario LDAPS falla con `Verify return code: 21`.

---

## 3. Pasos de despliegue

Desde el servidor Ubuntu, en la carpeta del proyecto:

```bash
# 1. Copiar el ejemplo de variables de entorno
cp .env.example .env

# 2. Editar .env con los valores reales (API_KEY, TENANT_ID, CLIENT_ID, CLIENT_SECRET, AD_APPROVAL_GROUP_ID)
nano .env

# 3. Asegurar que AD_BIND_USER y AD_BIND_PASSWORD usen la cuenta de servicio:
#    AD_BIND_USER=sittiad@unetrans.com.co
#    AD_BIND_PASSWORD=S1tt1M3d3ll1n2025++

# 4. (Opcional) Activar desbloqueo real solo cuando estés listo:
#    DAILY_UNLOCK_DRY_RUN=false
#    DAILY_UNLOCK_ENABLED=false   # se activa solo tras validar el dry-run

# 5. Construir y levantar
docker compose up -d --build

# 6. Verificar
docker compose ps
docker compose logs -f ad-support-agent
curl http://localhost:3978/health   # debe devolver {"status":"ok","service":"ad-support-agent"}
```

### Validar el desbloqueo programado (dry-run)

```bash
# Ejecutar la tarea manualmente en modo dry-run (no modifica AD)
docker compose exec ad-support-agent \
  DRY_RUN=true DAILY_UNLOCK_ENABLED=false \
  python /app/scripts/daily_ad_unlock.py

# Revisar el log
cat /app/logs/daily_unlock.log
```

### Activar desbloqueo real

Cuando hayas validado que el dry-run lista correctamente las cuentas bloqueadas:

```bash
# Editar .env
DAILY_UNLOCK_DRY_RUN=false
DAILY_UNLOCK_ENABLED=false   # mantener false hasta que estés 100% seguro

# Reiniciar para que cron tome los nuevos valores
docker compose restart ad-support-agent
```

> ⚠️ **Regla de seguridad:** mantén `DAILY_UNLOCK_ENABLED=false` hasta que hayas revisado manualmente el reporte del dry-run durante al menos 1 semana. Nunca pongas `true` sin haber validado primero.

---

## 4. Estructura de archivos generados para Docker

```
ad-support-agent/
├── Dockerfile                   # Imagen multi-stage (builder + runtime)
├── .dockerignore               # Qué excluir de la imagen
├── docker-compose.yml          # Orquestación (puerto 3978, volumes, red)
├── docker-entrypoint.sh        # Migraciones + cron + FastAPI
├── .env.example                # Plantilla de variables de entorno
├── scripts/daily_ad_unlock.py  # Tarea diaria de desbloqueo (dry-run por defecto)
├── app/services/active_directory.py  # list_locked_enabled_users() (LDAP masivo)
└── tests/test_active_directory_ldap.py  # pruebas de la nueva función
```

### `docker-entrypoint.sh`
1. Carga `.env`.
2. Valida variables obligatorias (`API_KEY`, `AD_BIND_USER`, etc.).
3. Ejecuta `alembic upgrade head`.
4. Configura cron para las 07:00 (hora del contenedor, `TZ=America/Bogota`).
5. Arranca `python -m app.main` bajo `tini` (init proces adecuado para contenedores).

### `scripts/daily_ad_unlock.py`
- Modo **dry-run por defecto**: solo lista cuentas bloqueadas, no toca AD.
- Para activar: `DRY_RUN=false DAILY_UNLOCK_ENABLED=false` (primero validar), luego `DAILY_UNLOCK_ENABLED=true`.
- Todo queda auditado en `logs/audit.jsonl` (acción `AUTO_UNLOCK`) y en `logs/daily_unlock.log`.

---

## 5. Integración con las 2 apps ya desplegadas

Si las otras aplicaciones usan una red Docker personalizada, agrega al final de `docker-compose.yml`:

```yaml
networks:
  ad-support-net:
    external:
      name: <nombre-de-la-red-existente>
```

O conecta el contenedor después de levantarlo:

```bash
docker network connect <red-existente> ad-support-agent
```

Si necesitas que las otras apps llamen a los endpoints de este servicio (p. ej. `GET /api/v1/users/{username}`), el host dentro de la red Docker es `ad-support-agent` y el puerto interno `3978`.

---

## 6. Logs y auditoría

| Ruta | Contenido |
|------|-----------|
| `/app/logs/audit.jsonl` | Eventos de auditoría (incluye `AUTO_UNLOCK` del desbloqueo programado). |
| `/app/logs/daily_unlock.log` | Log propio de la tarea diaria (inicio, fin, cuentas encontradas, desbloqueadas, fallos). |
| `/app/logs/cron.log` | Salida de cron (stdout/stderr del script diario). |
| `stdout` del contenedor | Logs de FastAPI y del worker de aprobaciones (cada 15 s). |

Rotación de logs: el contenedor usa `cron` y escribe a archivos; en producción se recomienda montar un volumen o usar `docker logs` con driver `json-file` y opciones `max-size`/`max-file`.

---

## 7. Migración de `.env` desde Windows

Si llevas el `.env` de Windows, ten en cuenta:

| Variable | Acción |
|----------|--------|
| `AD_BIND_USER` | Poner `sittiad@unetrans.com.co` |
| `AD_BIND_PASSWORD` | Poner `S1tt1M3d3ll1n2025++` |
| `SESSION_SECRET` | Eliminar (ya no existe; se retiró con la Mesa de Ayuda). |
| `HELPDESK_REDIRECT_URI` | Eliminar (solo para scripts antiguos de OAuth). |

---

## 8. Conexión con Microsoft Teams sin Azure (túnel + Teams Developer CLI)

El bot **Helios** (`dc542ec7-8763-486a-9093-6503b52478e8`) es una app **Teams-managed** creada desde el Teams Developer Portal, no un Azure Bot. Su `Messaging endpoint` se puede consultar/actualizar con el **Teams Developer CLI** sin suscripción de Azure.

### 8.1 Túnel público actual: Tailscale Funnel

El servidor está en red privada (`10.250.99.78`), así que Teams necesita una URL HTTPS pública hacia el puerto `3978`. Actualmente se publica con **Tailscale Funnel**, que entrega una URL fija sin abrir puertos ni depender de Azure:

- URL pública: `https://nitor-unetrans.tail662291.ts.net`
- Endpoint de Teams: `https://nitor-unetrans.tail662291.ts.net/api/messages`
- Servicio local detrás del proxy: `http://127.0.0.1:3978`

> ℹ️ El bot se llama **Helios**; el hostname de Tailscale conserva el nombre histórico `nitor-unetrans` para no invalidar el endpoint de Teams.

Instalación y activación (ya aplicada en el servidor):

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo systemctl enable --now tailscaled

# Une el servidor al tailnet con un hostname fijo (imprime una URL para iniciar sesión)
sudo tailscale up --hostname=nitor-unetrans --accept-dns=false

# Desactivar expiración de clave del nodo en la consola de Tailscale:
# https://login.tailscale.com/admin/machines -> nitor-unetrans -> ⋯ -> Disable key expiry

# Publicar el puerto 3978 (la primera vez pide habilitar Funnel en la consola)
sudo tailscale funnel 3978

# Dejarlo persistente en segundo plano (se restaura al reiniciar)
sudo tailscale funnel --bg 3978
tailscale funnel status
```

Verificar desde el PC (sin necesidad de estar conectado al tailnet):

```bash
curl -4 -s https://nitor-unetrans.tail662291.ts.net/health
# {"status":"ok","service":"ad-support-agent"}
```

> ℹ️ Funnel está en beta y depende de que el nodo siga activo en el tailnet. Si se cambia el hostname o se recrea el nodo, cambia la URL y hay que actualizar el endpoint (ver 8.4).

### 8.2 Alternativa anterior: Dev Tunnel (deshabilitado)

El túnel anterior usaba el CLI de **Dev Tunnels** (`/usr/local/bin/devtunnel`) y su servicio `adtunnel.service` quedó deshabilitado al migrar a Tailscale Funnel.

- Tunnel ID anterior: `giant-dog-zftt01w.use2`
- URL anterior: `https://giant-dog-zftt01w-3978.use2.devtunnels.ms`

Solo se usaría como alternativa temporal. Crear un túnel persistente (máximo 30 días):

```bash
devtunnel user login -d          # cuenta Microsoft o GitHub del servidor
devtunnel create --allow-anonymous -e 30d
# Guardar el Tunnel ID que imprime (ej. xxxxx.use2)

devtunnel port create <TUNNEL_ID> -p 3978
nohup devtunnel host <TUNNEL_ID> > ~/devtunnel.log 2>&1 &
cat ~/devtunnel.log              # ver "Connect via browser: https://..."
```

> ⚠️ El túnel expira a los **30 días**. Si se recrea con otro ID, cambia la URL y hay que actualizar el endpoint (ver 8.4).

#### 8.2.1 Dejarlo como servicio systemd (Dev Tunnel)

```bash
pkill -f "devtunnel host <TUNNEL_ID>" || true

sudo tee /etc/systemd/system/adtunnel.service > /dev/null <<'EOF'
[Unit]
Description=Dev Tunnel Helios AD Support Agent
After=network-online.target docker.service
Wants=network-online.target

[Service]
User=poc2
Environment=HOME=/home/poc2
ExecStart=/usr/local/bin/devtunnel host <TUNNEL_ID>
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now adtunnel
sudo systemctl status adtunnel --no-pager
```

Verificar desde el servidor o desde el PC:

```bash
curl -s https://<TUNNEL_ID_SIN_CLUSTER>-3978.use2.devtunnels.ms/health
# {"status":"ok","service":"ad-support-agent"}
```

Para el túnel anterior (actualmente deshabilitado):

```bash
curl -s https://giant-dog-zftt01w-3978.use2.devtunnels.ms/health
```

### 8.3 Consultar y actualizar el endpoint de Teams (sin Azure)

En el PC (requiere Node.js >= 20):

```bash
npm install -g @microsoft/teams.cli@latest
teams login --device-code
teams app bot get dc542ec7-8763-486a-9093-6503b52478e8
# Debe imprimir: tm   (Teams-managed; si imprime "azure" el bot vive en Azure)
```

Actualizar el endpoint a la URL pública actual (Tailscale Funnel):

```bash
teams app update dc542ec7-8763-486a-9093-6503b52478e8 \
  --endpoint "https://nitor-unetrans.tail662291.ts.net/api/messages"
```

El comando hace automáticamente:
- Cambia `messagingEndpoint` del bot en el Developer Portal.
- Agrega el dominio del endpoint a `validDomains`.
- Sube la versión patch de la app (p. ej. `1.0.1` → `1.0.2`). Si Teams no refleja el cambio, desinstalar y reinstalar la app en Teams:
  `https://teams.microsoft.com/l/app/dc542ec7-8763-486a-9093-6503b52478e8?installAppPackage=true&appTenantId=7ead85f8-a0a6-4c68-b709-4dfdc4601320`

Verificar que el endpoint apunta al túnel y que llega al servidor:

```bash
teams app get dc542ec7-8763-486a-9093-6503b52478e8 --json

# Un POST sin JWT debe llegar al servidor y responder con error (no quedarse en timeout)
curl -4 -i -X POST https://nitor-unetrans.tail662291.ts.net/api/messages
```

Luego probar en Teams escribiendo `hola` a **Helios** y revisar los logs:

```bash
# Desde cualquier carpeta (no requiere estar en la carpeta del compose)
docker logs -f --tail 50 ad-support-agent
```

Deben aparecer `POST /api/messages HTTP/1.1 200 OK` y `[TEAMS] ... message='hola'`.

### 8.4 Si el túnel cambia de URL

1. Obtener la nueva URL pública (`tailscale funnel status` o `~/devtunnel.log` si es Dev Tunnel) y actualizar el DNS/hostname si aplica.
2. Ejecutar en el PC:
   ```bash
   teams app update dc542ec7-8763-486a-9093-6503b52478e8 \
     --endpoint "https://<nueva-url>/api/messages"
   ```
3. Confirmar con `teams app get dc542ec7-8763-486a-9093-6503b52478e8 --json` y probar en Teams.

---

## 9. Troubleshooting rápido

| Síntoma | Causa probable | Acción |
|---------|----------------|--------|
| `docker compose logs` dice `no configuration file provided` | Estás fuera de la carpeta del proyecto en el servidor | Usar `docker logs -f --tail 50 ad-support-agent` o entrar a la carpeta con `docker-compose.yml` |
| Teams no responde y logs no muestran `POST /api/messages` | Endpoint de Teams apunta a una URL vieja/caída | Verificar `teams app get dc542ec7-... --json` y `curl .../health`; actualizar endpoint con `teams app update` |
| `curl .../health` no responde | Funnel/Tailscale caído o Dev Tunnel detenido | `tailscale status`, `tailscale funnel status`, `systemctl status tailscaled`; si se usa Dev Tunnel: `sudo systemctl status adtunnel` |
| `Falta AD_BIND_USER` | `.env` no cargado o variable vacía | Revisar `.env` y `docker compose config` |
| LDAPS `Verify return code: 21` | CA del DC no instalada en Ubuntu | Instalar CA (ver docs/06 §3.2) |
| `0 bloqueadas` en dry-run | Filtro LDAP no coincide o cuenta de servicio sin permisos de lectura | Validar `Get-ADUser` con `sittiad` y revisar OU base (`_base_dn()`) |
| Cron no ejecuta | `cron` no arrancó en el contenedor | Revisar `docker compose logs ad-support-agent` y asegurar que `service cron start` corra |
| Puerto 3978 ocupado | Otra app ya usa ese puerto | Cambiar mapeo en `docker-compose.yml` a `3979:3978` |

---

## 10. Próximos pasos después del despliegue

1. Ejecutar `docker compose up -d --build` y validar `/health`.
2. Correr `daily_ad_unlock.py` en dry-run durante 1 semana y revisar `daily_unlock.log`.
3. Cuando estés seguro, poner `DAILY_UNLOCK_ENABLED=false` + `DAILY_UNLOCK_DRY_RUN=false` y reiniciar.
4. Activar `DAILY_UNLOCK_ENABLED=true` solo cuando quieras desbloqueo automático real.
