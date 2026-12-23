FROM docker:cli AS client
FROM python:3.12-slim
COPY --from=client /usr/local/bin/docker /usr/local/bin/docker
WORKDIR /srv
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt && mkdir /data && chown 10001:10001 /data
COPY runner/ runner/
COPY demo/ demo/
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
