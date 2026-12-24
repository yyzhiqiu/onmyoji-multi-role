FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends adb ca-certificates && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir aiohttp==3.13.2
RUN useradd --uid 10001 --create-home app
WORKDIR /app
COPY app.py index.html login.html scrcpy-server.jar ./
COPY static ./static
ENV PYTHONUNBUFFERED=1 HOME=/state STATE_DIR=/state
USER 10001:10001
EXPOSE 8080
CMD ["python","app.py"]
