FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py cellartracker.py history.py plaid_client.py prices.py migrate.py index.html VERSION ./
COPY db ./db
ARG APP_BUILD=dev
ENV APP_BUILD=$APP_BUILD PORT=8793
RUN useradd --system --uid 10001 app
USER app
EXPOSE 8793
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8793/health',timeout=4).status==200 else 1)"
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8793", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]
