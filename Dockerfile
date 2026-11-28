FROM python:3.14-slim

# lets the deploy playbook prune only this project's old images
LABEL app=video-translator

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libfribidi0 libglib2.0-0 fonts-noto-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# CPU-only torch: the default Linux wheels pull several GB of CUDA libraries
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir torch torchvision -c constraints.txt --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt

COPY app ./app

# Database, uploads and downloaded models all live in /app/data
ENV DATA_DIR=/app/data \
    HF_HOME=/app/data/models/huggingface \
    EASYOCR_MODULE_PATH=/app/data/models/easyocr \
    HOST=0.0.0.0 \
    PORT=8000 \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 1000 app && mkdir -p /app/data && chown app:app /app/data
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login', timeout=4)"
CMD ["python", "-m", "app"]
