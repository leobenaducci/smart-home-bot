# Parakeet speech to text on the CPU: no CUDA base, so the image is a few
# hundred MB where the whisper one is ~5 GB, and nothing is taken from a card.
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py .

EXPOSE 8000
CMD ["python3", "server.py"]
