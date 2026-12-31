# One container: the FastAPI backend, also serving the web build of the app.
# Build:  docker build -t nisaarthi .
# Run:    docker run -p 8000:8000 --env-file backend/.env -v nisaarthi-data:/app/backend/data nisaarthi
# Then open http://localhost:8000 (app) or http://localhost:8000/docs (API).

FROM node:20-alpine AS web
WORKDIR /web
COPY mobile/package.json mobile/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY mobile/ ./
# The app talks to the same server it was loaded from
ENV VITE_API_URL=same-origin
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt
COPY backend/ backend/
COPY --from=web /web/dist mobile/dist
WORKDIR /app/backend
EXPOSE 8000
# Render, Railway and similar hosts set PORT; locally it defaults to 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
