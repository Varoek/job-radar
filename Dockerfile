FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    JOBRADAR_CONFIG=/config/config.yaml

WORKDIR /srv/jobradar
COPY requirements.txt requirements-dev.txt ./
RUN pip install -r requirements.txt -r requirements-dev.txt

COPY app ./app
COPY tests ./tests
COPY config/config.example.yaml ./config/config.example.yaml
COPY config/cv ./config/cv
COPY scripts ./scripts
COPY pytest.ini ./

EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8090/healthz', timeout=4).status == 200 else 1)"

CMD ["python", "-m", "app", "serve"]
