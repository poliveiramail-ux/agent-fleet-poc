# Uma só imagem para o portal e para o executor de agentes (ver docker-compose.yml).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml ./
COPY fleet ./fleet
COPY registry ./registry
RUN pip install .

# As definições (agents/, skills/, publicado/, fontes.yaml, .env) vêm da pasta do
# repositório, montada em /fleet-home: o que o criador grava fica no seu PC.
ENV FLEET_HOME=/fleet-home FLEET_HOST=0.0.0.0
WORKDIR /fleet-home
CMD ["fleet", "portal"]
