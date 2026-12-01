FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY app ./app
COPY docker-entrypoint.sh /usr/local/bin/gobet-entrypoint
RUN pip install --no-cache-dir .     && chmod 0755 /usr/local/bin/gobet-entrypoint     && mkdir -p /data /app/data     && useradd --system --uid 10001 gobet     && chown -R gobet:gobet /data /app/data

EXPOSE 8000
ENTRYPOINT ["gobet-entrypoint"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
