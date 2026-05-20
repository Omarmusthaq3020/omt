FROM python:3.11-slim

# Install minimal system deps
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python dependencies
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Copy backend code
COPY backend /app/backend

# Copy static frontend files
COPY frontend /app/frontend

# Environment and port handling (Azure will set WEBSITES_PORT)
ENV PORT=8080
EXPOSE 8080

# Start the app, prefer WEBSITES_PORT when Azure provides it
CMD ["sh", "-c", "uvicorn backend.main:app --host 0.0.0.0 --port ${WEBSITES_PORT:-${PORT:-8080}}"]
