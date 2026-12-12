FROM node:22-slim AS frontend
WORKDIR /build
COPY package/frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY package/frontend/ ./
RUN npm run build

FROM python:3.11-slim
WORKDIR /app
COPY package/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY package/backend/app /app/backend/app
COPY --from=frontend /build/dist /app/static
COPY package/main.py /app/main.py
ENV SERVER_HOST=0.0.0.0 SERVER_PORT=9800 DATA_DIR=/app/data PYTHONUNBUFFERED=1
EXPOSE 9800
CMD ["python", "main.py"]
