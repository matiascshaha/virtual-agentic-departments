# The eval sandbox: the same base as the department's own image (src/vdept/images.py, BASE_DOCKERFILE),
# with vdept installed from this checkout, plus the sample apps' tools (pytest, ruff).
FROM python:3.12-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends git gh ca-certificates openssh-client \
 && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md /opt/vdept-src/
COPY src /opt/vdept-src/src
RUN pip install --no-cache-dir /opt/vdept-src pytest ruff
COPY evals/environment/setup_trial.py evals/environment/channel.py /opt/evals/
ENV PYTHONUNBUFFERED=1
# The Claude Code CLI refuses to skip permission prompts as root, so agents run as a user.
RUN useradd --create-home --uid 1000 agent \
 && mkdir -p /srv/git /srv/dept /task \
 && chown agent /srv/git /srv/dept /task
USER agent
WORKDIR /home/agent
