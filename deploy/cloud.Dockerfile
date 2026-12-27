FROM python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e
WORKDIR /opt/harbor
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 SIMHARBOR_HOME=/data SIMHARBOR_INSPECT_ONLY=1
# cloud_lab builds this image from a temporary, explicitly selected set of files.
COPY simharbor/ ./simharbor/
RUN chmod -R a=rX /opt/harbor && mkdir -p /data /profile && touch /data/.keep /profile/.keep \
    && chown -R 65532:65532 /data /profile && chmod 700 /data /profile
USER 65532:65532
ENTRYPOINT ["python","-m","simharbor.cloud_image"]
