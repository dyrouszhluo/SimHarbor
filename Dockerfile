FROM python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e
WORKDIR /opt/harbor
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY simharbor/__init__.py simharbor/api.py simharbor/gateway.py simharbor/console_relay.py simharbor/common.py simharbor/errors.py ./simharbor/
COPY simharbor/web ./simharbor/web
COPY simharbor/workspace_guest.py ./simharbor/
COPY examples/bookmark_driver.py ./
# The source checkout may be private (umask 077). Normalize only the
# allowlisted image payload, keeping the files root-owned and read-only.
RUN chmod -R a=rX /opt/harbor
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["python", "-m", "simharbor.gateway"]
