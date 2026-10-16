FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends cron curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /var/sewasetu/uploads /var/log/sewasetu \
    && crontab /app/deploy/crontab

EXPOSE 8000
# Run migrations on startup before binding ASGI application
CMD ["sh", "-c", "python /app/migrate.py && uvicorn asgi:application --host 0.0.0.0 --port 8000 --workers 4"]
