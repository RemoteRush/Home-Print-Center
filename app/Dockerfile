# Home Print Center application image
FROM python:3.12-slim

ARG WITH_SCAN=0
RUN apt-get update && apt-get install -y --no-install-recommends \
        $(if [ "$WITH_SCAN" = 1 ]; then echo sane-utils; fi) \
        cups-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/app
COPY requirements.txt scan-requirements.txt ./
RUN pip install --no-compile --no-cache-dir -r requirements.txt $(if [ "$WITH_SCAN" = 1 ]; then echo "-r scan-requirements.txt"; fi) \
    && useradd --uid 1000 --create-home --shell /usr/sbin/nologin appuser \
    && install -d -m 0700 -o appuser -g appuser /data

COPY healthcheck.py /usr/local/bin/healthcheck.py
RUN chmod 0755 /usr/local/bin/healthcheck.py

COPY ipp_client.py ./
COPY guard.py devices.py updates.py server.py ./
COPY static/ ./static/

ARG HPC_REVISION=
ENV HPC_REVISION=${HPC_REVISION}
USER appuser
EXPOSE 8084

CMD ["python", "-c", "import socket, uvicorn; uvicorn.run('server:app', host=socket.gethostbyname(socket.gethostname()), port=8084, access_log=False, proxy_headers=False, ws='none', limit_concurrency=12, timeout_keep_alive=3)"]
