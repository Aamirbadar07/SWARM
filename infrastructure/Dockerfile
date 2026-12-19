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
RUN chmod -R a+rX /app/backend /app/merchants /app/shared /app/frontend/out /app/start.py
ENV SWARM_DEPLOYED=1 PORT=8080
USER 65532
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python","-c","import os,urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:'+os.getenv('PORT','8080')+'/api/health',timeout=2).status!=200)"]
CMD ["python","start.py"]
