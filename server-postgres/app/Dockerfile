# Hardened runtime aligned with ISO/IEC 27001 A.8.9 & ISO/IEC 25010
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FORWARDED_ALLOW_IPS=127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && addgroup --system --gid 10001 appuser \
    && adduser --system --uid 10001 --ingroup appuser --no-create-home appuser

COPY server.py .
COPY ftu_qc ./ftu_qc
COPY static ./static
RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8313

HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8313/api/health', timeout=2).read()" || exit 1

CMD ["sh", "-c", "exec uvicorn server:app --host 0.0.0.0 --port 8313 --no-server-header --proxy-headers --forwarded-allow-ips \"$FORWARDED_ALLOW_IPS\""]
