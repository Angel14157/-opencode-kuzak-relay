# Cloud Relay — PC Apagada Soportada

Este relay permite que tu **móvil siga funcionando aunque la PC Windows esté apagada**, con **link permanente** y **password `kuzak` que nunca expira** (estilo Antigravity).

## Cómo funciona

```
Teléfono ──► https://tu-app.fly.dev/?token=kuzak ──► Cloud Relay (siempre ON)
                                              │
                                 ┌────────────┴────────────┐
                                 │                         │
                              PC OFFLINE              PC ONLINE
                                 │                         │
                           Responde con              Hace proxy a
                           Gemini en cloud      http://TU_PC:8766 (acciones reales)
                           + guarda history     + sincroniza historial
```

## Despliegue en 3 comandos (Fly.io - gratis)

```bash
# 1. Instalar flyctl y login
fly auth login

# 2. Desde la raíz del proyecto:
fly launch --config cloud_relay/fly.toml --no-deploy
fly volumes create relay_data --region mia --size 1

# 3. Configurar secrets y desplegar
fly secrets set GEMINI_API_KEY=tu_api_key
# Opcional: si quieres que haga proxy a tu PC cuando esté encendida (Tailscale IP):
fly secrets set WINDOWS_HOST_URL=http://100.x.y.z:8766

fly deploy --config cloud_relay/fly.toml
```

URL permanente: `https://asistente-kuzak-relay.fly.dev/?token=kuzak`  
Nunca expira, password `kuzak`.

**Alternativas gratuitas:**
- **Render:** `New Web Service` → `cloud_relay/server.py` → `python server.py` → ENV `GEMINI_API_KEY`
- **Railway:** `railway up` con `cloud_relay/`
- **Docker en tu VPS:** `docker build -f cloud_relay/Dockerfile -t relay . && docker run -p 8766:8766 -e GEMINI_API_KEY=... relay`

## Uso local sin deploy (solo PC encendida)

Si no quieres cloud, el link local ya funciona:

```bash
python windows_host/main.py
# Muestra:
# 🔗 http://192.168.1.100:8766  |  password kuzak
# Escanea QR con el móvil
```

Pero **requiere PC encendida**. Para PC apagada **debes** desplegar el relay.

## Copiar PWA al relay

Antes de `fly deploy`:
```bash
mkdir -p cloud_relay/static
cp -r windows_host/static/* cloud_relay/static/
```

## Env vars del relay

| Var | Descripción | Default |
|-----|-------------|---------|
| `GEMINI_API_KEY` | API key para responder en cloud | (simulacro si falta) |
| `PORT` | Puerto interno | 8080 (Fly) / 8766 (local) |
| `WINDOWS_HOST_URL` | URL de tu PC para proxy cuando esté online | vacío |
| `SQLITE_DB_PATH` | DB persistente | ./data/relay_memory.db |

## Seguridad

- Password fijo `kuzak` hasheado con `hmac.compare_digest` (timing-safe)
- Nunca expira (`Max-Age=315360000` ~10 años + verificación sin TTL)
- HTTPS forzado en Fly/Render
- Para máxima seguridad, añade Cloudflare Access delante si lo necesitas
