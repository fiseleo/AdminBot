FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1

# opencv-python-headless still links against libGL/libglib at import time
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
# pip < 26.2.2 vendors a certifi that still trusts the compromised eMudhra/emSign CA
RUN pip install --no-cache-dir --upgrade "pip>=26.2.2"
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV DATA_DIR=/app/data
RUN mkdir -p /app/data

EXPOSE 8080

CMD ["python", "bot.py"]
