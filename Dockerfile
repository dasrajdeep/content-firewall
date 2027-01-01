FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

COPY contentfirewall/ ./contentfirewall/
COPY pyproject.toml .

RUN pip install --no-cache-dir .[cloud]

ENV PORT=8080
ENV PROVIDER=openai
ENV APP_MODULE=contentfirewall.web:app
ENV PYTHONUNBUFFERED=1

EXPOSE 8080

CMD ["sh", "-c", "exec uvicorn ${APP_MODULE} --host 0.0.0.0 --port ${PORT}"]
