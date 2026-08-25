"""
Cloud Relay - Servidor Always-On para modo PC apagada

Permite usar el teléfono aunque la PC Windows esté apagada.
Es un servidor HTTP ligero (sin dependencias externas) que:
- Sirve la misma PWA móvil (copia de windows_host/static)
- Guarda conversaciones en SQLite en la nube (persistente)
- Usa Gemini directamente cuando la PC está offline
- Si la PC está online (WINDOWS_HOST_URL configurado), hace proxy al host local

Despliegue: Fly.io / Render / Railway / Docker (siempre encendido)
Password permanente: kuzak (nunca expira)
"""
import os
import sys
import json
import sqlite3
import logging
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Config
PERMANENT_PASSWORD = "kuzak"
PORT = int(os.getenv("PORT", os.getenv("CLOUD_RELAY_PORT", 8766)))
# Soportar tanto GEMINI_API_KEY como OPENCODE_ZEN_API_KEY (alias para OpenCode)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "") or os.getenv("OPENCODE_ZEN_API_KEY", "") or os.getenv("GOOGLE_API_KEY", "")
# Para OpenCode (Muse Spark) usamos el mismo key via proxy OpenCode Zen
OPENCODE_ZEN_API_KEY = os.getenv("OPENCODE_ZEN_API_KEY", "") or GEMINI_API_KEY
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY", "")
WINDOWS_HOST_URL = os.getenv("WINDOWS_HOST_URL", "").rstrip("/")  # ej: http://192.168.1.100:8766
DB_PATH = os.getenv("SQLITE_DB_PATH", "./data/relay_memory.db")
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

logging.basicConfig(level=getattr(logging, LOG_LEVEL), format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("CloudRelay")

# Static dir: primero intentar ./static, luego ../windows_host/static
STATIC_CANDIDATES = [Path(__file__).parent / "static", Path(__file__).parent.parent / "windows_host" / "static"]
STATIC_DIR = next((p for p in STATIC_CANDIDATES if p.exists()), STATIC_CANDIDATES[0])
STATIC_DIR.mkdir(parents=True, exist_ok=True)

# --- DB helpers (simple SQLite, compatible con MemoryManager) ---
def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL, content TEXT NOT NULL, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP)""")
        conn.commit()

def add_history(role: str, content: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("INSERT INTO history (role, content) VALUES (?, ?)", (role, content))
        conn.commit()

def get_history(limit=50):
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("SELECT role, content FROM history ORDER BY id DESC LIMIT ?", (limit,))
        rows = cur.fetchall()
        return [{"role": r[0], "content": r[1]} for r in reversed(rows)]

# --- Real OpenCode sync (PC apagada) ---
def load_real_opencode_sessions():
    """Carga sesiones reales sincronizadas desde opencode_sync/sessions.json si existe."""
    candidates = [
        Path(__file__).parent / "opencode_sync" / "sessions.json",
        Path(__file__).parent.parent / "opencode_sync" / "sessions.json",
        STATIC_DIR / ".." / "opencode_sync" / "sessions.json",
        Path("opencode_sync/sessions.json"),
        Path("cloud_relay/opencode_sync/sessions.json"),
    ]
    for p in candidates:
        try:
            if p.exists():
                j = json.loads(p.read_text(encoding="utf-8"))
                return j
        except Exception as e:
            logger.debug(f"No se pudo leer {p}: {e}")
    return None

def get_real_models():
    """Lista modelos reales usados en sesiones de OpenCode."""
    data = load_real_opencode_sessions()
    if not data or not data.get("sessions"):
        return None
    seen = {}
    for s in data["sessions"]:
        m = s.get("model")
        if not m:
            continue
        mid = m.get("id") if isinstance(m, dict) else str(m)
        prov = m.get("providerID") if isinstance(m, dict) else "opencode"
        if mid and mid not in seen:
            seen[mid] = {"id": mid, "label": f"{prov}/{mid}", "provider": prov}
    return list(seen.values()) if seen else None

# --- LLM helper (OpenCode Zen / Gemini) ---
def call_gemini(prompt: str, system_prompt: str = "", model_id: str = "muse-spark-1.2-contributor-free") -> str:
    # Priorizar Zen para modelos opencode (Muse, etc)
    is_opencode_model = model_id.startswith("opencode/") or model_id in ["muse-spark-1.2-contributor-free", "muse-spark-1.2", "deepseek-v4-flash-free", "hy3-free"] or "/" not in model_id and model_id.startswith("muse")
    # Limpiar prefijo opencode/
    clean_model = model_id.replace("opencode/", "")
    api_key = OPENCODE_ZEN_API_KEY if is_opencode_model and OPENCODE_ZEN_API_KEY else GEMINI_API_KEY or OPENCODE_ZEN_API_KEY
    if not api_key:
        return f"[MODO SIMULACRO] Configura OPENCODE_ZEN_API_KEY en Render → Environment. Prompt: {prompt}"

    # Si es modelo OpenCode Zen, usar endpoint Zen
    if is_opencode_model and OPENCODE_ZEN_API_KEY:
        try:
            # Zen usa endpoint OpenAI-compatible: https://opencode.ai/zen/v1/responses o /v1/chat/completions
            # Para muse-spark y deepseek usamos /v1/responses o /v1/chat/completions según docs
            # Detectar endpoint por modelo
            if clean_model in ["muse-spark-1.2-contributor-free", "muse-spark-1.2", "grok-build-0.1", "gpt-5.3-codex-spark"]:
                url = "https://opencode.ai/zen/v1/responses"
                payload = json.dumps({
                    "model": clean_model,
                    "input": (system_prompt + "\n\n" + prompt) if system_prompt else prompt
                }).encode()
            else:
                url = "https://opencode.ai/zen/v1/chat/completions"
                payload = json.dumps({
                    "model": clean_model,
                    "messages": [
                        {"role": "system", "content": system_prompt or "Eres un asistente útil."},
                        {"role": "user", "content": prompt}
                    ]
                }).encode()
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode())
                # Respuestas Zen: /responses -> output[0].content[0].text, /chat/completions -> choices[0].message.content
                if "output" in data and data["output"]:
                    # /responses
                    try:
                        return data["output"][0]["content"][0]["text"]
                    except:
                        return json.dumps(data)[:2000]
                if "choices" in data and data["choices"]:
                    return data["choices"][0]["message"]["content"]
                return json.dumps(data)[:2000]
        except Exception as e:
            logger.warning(f"Zen API falló ({e}), probando Gemini fallback")
            # caer a Gemini si falla

    # Fallback Gemini
    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        full = f"{system_prompt}\n\n{prompt}" if system_prompt else prompt
        resp = client.models.generate_content(model="gemini-3.7-flash", contents=full)
        return resp.text if hasattr(resp, "text") else str(resp)
    except Exception as e:
        logger.warning(f"google-genai falló ({e}), probando REST fallback")
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={api_key}"
            payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode()
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode())
                return data["candidates"][0]["content"]["parts"][0]["text"]
        except Exception as e2:
            return f"Error LLM: {e} / {e2}"

# --- Proxy to Windows host when online ---
def try_proxy_to_windows(path: str, method="GET", body=None, headers=None):
    if not WINDOWS_HOST_URL:
        return None
    url = WINDOWS_HOST_URL + path
    try:
        data = json.dumps(body).encode() if body else None
        req = urllib.request.Request(url, data=data, method=method)
        if headers:
            for k,v in headers.items():
                req.add_header(k, v)
        if data:
            req.add_header("Content-Type", "application/json")
        # Añadir token kuzak siempre
        req.add_header("Authorization", f"Bearer {PERMANENT_PASSWORD}")
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.read(), r.status, dict(r.headers)
    except Exception as e:
        logger.debug(f"Proxy a Windows falló ({url}): {e}")
        return None

def check_auth(handler) -> bool:
    parsed = urllib.parse.urlparse(handler.path)
    qs = urllib.parse.parse_qs(parsed.query)
    token = (qs.get("token") or qs.get("password") or [None])[0]
    if token == PERMANENT_PASSWORD:
        return True
    auth = handler.headers.get("Authorization","")
    if auth and PERMANENT_PASSWORD in auth:
        return True
    cookie = handler.headers.get("Cookie","")
    if f"token={PERMANENT_PASSWORD}" in cookie:
        return True
    # También aceptar body password en POST (se chequea fuera)
    return False

class RelayHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info("%s - - [%s] %s" % (self.client_address[0], self.log_date_time_string(), fmt%args))

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def do_OPTIONS(self):
        self.send_response(204); self._cors(); self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/health":
            return self._json({"status": "alive", "service": "cloud_relay", "pc_off_supported": True, "windows_host": WINDOWS_HOST_URL or "none", "mode": "cloud" if not WINDOWS_HOST_URL else "hybrid"})
        if path == "/api/config":
            return self._json({"password_hint": "kuzak", "expires": "never", "cloud": True})
        if path == "/api/opencode/sessions":
            if not check_auth(self):
                return self._json({"error": "No autorizado. Usa ?token=kuzak"}, 401)
            data = load_real_opencode_sessions()
            if data:
                return self._json(data)
            return self._json({"sessions": [], "projects": [], "note": "No hay sync aun. Ejecuta windows_host/core/opencode_sync.py en la PC."})
        if path == "/api/opencode/models":
            if not check_auth(self):
                return self._json({"error": "No autorizado"}, 401)
            models = get_real_models()
            if models:
                return self._json({"models": models, "source": "real"})
            # fallback a lista generica
            return self._json({"models": [{"id": "opencode/deepseek-v4-flash-free", "label": "opencode/deepseek-v4-flash-free", "provider": "opencode"}, {"id": "gemini-3.7-flash", "label": "gemini/gemini-3.7-flash", "provider": "gemini"}], "source": "fallback"})
        if path == "/api/models":
            if not check_auth(self):
                return self._json({"error": "No autorizado"}, 401)
            models = get_real_models()
            if models:
                return self._json({"models": models, "source": "real"})
            # fallback: intentar leer del agent si está disponible (no en cloud)
            return self._json({"models": [{"id": "opencode/deepseek-v4-flash-free", "label": "opencode/deepseek-v4-flash-free", "provider": "opencode"}, {"id": "gemini-3.7-flash", "label": "gemini/gemini-3.7-flash", "provider": "gemini"}], "source": "fallback"})
        if path in ("/api/history", "/api/conversations"):
            if not check_auth(self):
                return self._json({"error": "No autorizado. Usa ?token=kuzak"}, 401)
            # Intentar proxy primero si Windows está online
            proxied = try_proxy_to_windows(self.path, "GET", headers=dict(self.headers))
            if proxied:
                data, status, hdrs = proxied
                self.send_response(status); self._cors()
                self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(data); return
            # Fallback local cloud DB
            qs = urllib.parse.parse_qs(parsed.query)
            limit = int((qs.get("limit") or ["50"])[0])
            return self._json({"history": get_history(limit), "source": "cloud"})
        if path == "/api/status":
            if not check_auth(self):
                return self._json({"error": "No autorizado"}, 401)
            # No hay win_control en cloud, devolver info cloud
            import platform
            return self._json({"status": {"cloud": True, "host": platform.node(), "relay": "alive"}, "server": "cloud_relay"})
        if path.startswith("/api/"):
            return self._json({"error": "No encontrado"}, 404)
        # Estáticos
        return self._serve_static(path)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length else b""
        try:
            data = json.loads(body.decode()) if body else {}
        except:
            data = {}

        if path == "/api/auth":
            pwd = data.get("password") or data.get("token") or ""
            if pwd == PERMANENT_PASSWORD:
                self.send_response(200); self._cors()
                self.send_header("Content-Type", "application/json")
                self.send_header("Set-Cookie", f"token={PERMANENT_PASSWORD}; Path=/; Max-Age=315360000; SameSite=Lax")
                self.end_headers()
                self.wfile.write(json.dumps({"ok": True, "expires": "never"}).encode())
                return
            return self._json({"ok": False, "error": "Usa: kuzak"}, 401)

        if path == "/api/chat":
            # Auth via header o body
            if not check_auth(self) and data.get("password") != PERMANENT_PASSWORD and data.get("token") != PERMANENT_PASSWORD:
                return self._json({"error": "No autorizado. Contraseña: kuzak"}, 401)
            text = (data.get("text") or data.get("message") or "").strip()
            if not text:
                return self._json({"error": "Texto vacío"}, 400)
            # Intentar proxy a Windows si online (para ejecutar acciones reales)
            proxied = try_proxy_to_windows("/api/chat", "POST", body={"text": text, "token": PERMANENT_PASSWORD}, headers={"Content-Type": "application/json"})
            if proxied:
                d, st, _ = proxied
                try:
                    j = json.loads(d.decode())
                    # Guardar también en cloud para historial unificado
                    add_history("user", text)
                    add_history("assistant", j.get("response",""))
                    self.send_response(st); self._cors()
                    self.send_header("Content-Type", "application/json"); self.end_headers()
                    self.wfile.write(d); return
                except:
                    pass
            # Fallback: responder desde cloud (OpenCode Zen si es modelo opencode, sino Gemini)
            add_history("user", text)
            hist = get_history(6)
            ctx = "\n".join([f"{h['role']}: {h['content']}" for h in hist[-6:]])
            prompt = f"Historial:\n{ctx}\n\nUsuario: {text}\nResponde conciso en español."
            model_id = data.get("model") or "muse-spark-1.2-contributor-free"
            resp = call_gemini(prompt, system_prompt="Eres el asistente del usuario (modo cloud, PC apagada). Responde útil y breve.", model_id=model_id)
            add_history("assistant", resp)
            return self._json({"success": True, "response": resp, "source": "cloud", "model": model_id})

        if path == "/api/approval":
            if not check_auth(self) and data.get("password") != PERMANENT_PASSWORD:
                return self._json({"error": "No autorizado"}, 401)
            # Aprobar en Windows si online
            proxied = try_proxy_to_windows("/api/approval", "POST", body=data)
            if proxied:
                d, st, _ = proxied
                self.send_response(st); self._cors()
                self.send_header("Content-Type", "application/json"); self.end_headers()
                self.wfile.write(d); return
            return self._json({"error": "Windows host offline, no hay pendiente en cloud"}, 200)

        return self._json({"error": "No encontrado"}, 404)

    def _serve_static(self, path):
        if path == "/" or path == "":
            path = "/index.html"
        rel = path.lstrip("/").replace("..","")
        fp = STATIC_DIR / rel
        if not fp.exists() or fp.is_dir():
            fp = STATIC_DIR / "index.html"
            if not fp.exists():
                return self._json({"error": "PWA no encontrada. Copia windows_host/static a cloud_relay/static"}, 404)
        try:
            content = fp.read_bytes()
            import mimetypes
            mime,_ = mimetypes.guess_type(str(fp))
            mime = mime or "application/octet-stream"
            if fp.suffix==".js": mime="application/javascript"
            self.send_response(200); self._cors()
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            if fp.name=="index.html":
                self.send_header("Cache-Control", "no-cache")
            else:
                self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(content)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status); self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

if __name__ == "__main__":
    init_db()
    print("\n" + "="*72)
    print("  ☁️  CLOUD RELAY - PC APAGADA SOPORTADA")
    print("="*72)
    print(f"  Puerto: {PORT}")
    print(f"  Password permanente: {PERMANENT_PASSWORD} (nunca expira)")
    print(f"  Static: {STATIC_DIR} ({'OK' if STATIC_DIR.exists() else 'MISSING'})")
    print(f"  GEMINI_API_KEY: {'OK' if GEMINI_API_KEY else 'MISSING'} | OPENCODE_ZEN_API_KEY: {'OK' if OPENCODE_ZEN_API_KEY else 'MISSING'}")
    print(f"  Windows Host URL: {WINDOWS_HOST_URL or 'none (solo cloud)'}")
    print(f"  DB: {DB_PATH}")
    print("="*72)
    print(f"  Link móvil (cuando despliegues): https://TU-APP.fly.dev/?token=kuzak")
    print("="*72 + "\n")
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), RelayHandler)
    logger.info(f"Cloud Relay escuchando en 0.0.0.0:{PORT}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Detenido")
