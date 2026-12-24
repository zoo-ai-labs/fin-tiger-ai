FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY data_etl/requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir -r requirements.lock setuptools==84.2.1 wheel==0.48.0
COPY data_etl /app/data_etl
RUN pip install --no-cache-dir --no-build-isolation --no-deps ./data_etl \
    && useradd --uid 10001 --create-home app
USER app
CMD ["python", "-m", "data_etl"]
