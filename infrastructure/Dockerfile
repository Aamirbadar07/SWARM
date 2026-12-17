FROM node:26-bookworm-slim AS ui
WORKDIR /ui
ENV NEXT_TELEMETRY_DISABLED=1
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

FROM python:3.14-slim
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock "psycopg[binary]>=3.2,<4"
COPY backend backend
COPY merchants merchants
COPY shared shared
COPY start.py .
COPY --from=ui /ui/out frontend/out
ENV SWARM_DEPLOYED=1 PORT=8080
USER 65532
CMD ["python","start.py"]
