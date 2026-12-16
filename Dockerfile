# The digest pins the exact base image; Dependabot (docker) proposes new ones weekly.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
WORKDIR /app
COPY requirements.txt .
# requirements.txt is a pip-compile lock with hashes: every package, transitive ones included, is pinned and verified.
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY bot.py .
ENV DB_PATH=/data/birthdays.db
VOLUME /data
CMD ["python", "bot.py"]
