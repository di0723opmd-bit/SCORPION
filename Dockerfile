FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080 \
    STATE_DIR=/data

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY scorpion_main.py scorpion_moltbook.py ./
RUN mkdir -p /data

EXPOSE 8080

# Forme « exec » : python est le processus 1 et reçoit SIGTERM (sauvegarde finale de l'état avant l'arrêt)
CMD ["python", "scorpion_main.py"]
