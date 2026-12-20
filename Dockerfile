# A single image for the portal and the agent executor (see docker-compose.yml).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml ./
COPY fleet ./fleet
COPY registry ./registry
RUN pip install .

# The definitions (agents/, skills/, publicado/, fontes.yaml, .env) come from the
# repository folder, mounted at /fleet-home: what the creator saves stays on your PC.
ENV FLEET_HOME=/fleet-home FLEET_HOST=0.0.0.0
WORKDIR /fleet-home
CMD ["fleet", "portal"]
