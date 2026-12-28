# The digest pins the exact base image; Dependabot (docker) proposes new ones weekly.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
WORKDIR /app
COPY requirements.txt .
# requirements.txt is a pip-compile lock with hashes: every package, transitive ones included, is pinned and verified.
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY bot.py .
ENV DB_PATH=/data/birthdays.db
VOLUME /data
CMD ["python", "bot.py"]
