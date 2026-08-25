FROM python:3.11-slim
WORKDIR /app
# Copiar servidor + pwa estática
COPY server.py ./
COPY requirements.txt ./
# Crear carpeta static y copiar PWA si existe en contexto superior
# (si haces docker build desde raíz: docker build -f cloud_relay/Dockerfile .)
RUN mkdir -p static data
# Si se construye desde raíz, descomentar:
# COPY windows_host/static ./static
# Si se construye desde cloud_relay/, copiar manual
COPY static ./static

RUN pip install --no-cache-dir -r requirements.txt

ENV PORT=8766
ENV SQLITE_DB_PATH=./data/relay_memory.db
ENV PYTHONUNBUFFERED=1

EXPOSE 8766
CMD ["python", "server.py"]
