FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && useradd -u 1000 -r -m bot \
    && install -d -m 0700 -o bot -g bot /data
COPY --chown=1000:1000 botapp ./botapp
RUN chmod -R a+rX /app/botapp
USER 1000:1000
RUN python -c "from botapp.main import make_dispatcher; from zoneinfo import ZoneInfo; ZoneInfo('Asia/Shanghai')"
ENTRYPOINT ["python", "-m", "botapp.main"]
