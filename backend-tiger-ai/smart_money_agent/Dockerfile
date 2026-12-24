FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY smart_money_agent/requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir -r requirements.lock setuptools==84.2.1 wheel==0.48.0
COPY smart_money_agent /app/smart_money_agent
COPY scripts/bootstrap.py /app/scripts/bootstrap.py
COPY database/current /app/database/current
COPY deploy /app/deploy
RUN pip install --no-cache-dir --no-build-isolation --no-deps ./smart_money_agent \
    && useradd --uid 10001 --create-home app \
    && mkdir -p /app/logs && chown app:app /app/logs
USER app
CMD ["python", "-m", "uvicorn", "smart_money_agent.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-access-log", "--log-config", "/app/deploy/logging.json"]
