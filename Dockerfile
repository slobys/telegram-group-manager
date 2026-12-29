FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
ARG WITH_OCR=0
ARG WITH_AI_IMAGES=0
ARG WITH_VIDEO=0
COPY requirements-ai-images.txt /app/requirements-ai-images.txt
RUN if [ "$WITH_OCR" = "1" ] || [ "$WITH_AI_IMAGES" = "1" ]; then \
      apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng \
      && rm -rf /var/lib/apt/lists/*; \
    fi
RUN if [ "$WITH_AI_IMAGES" = "1" ]; then \
      pip install --no-cache-dir -r /app/requirements-ai-images.txt \
      && apt-get update && apt-get install -y --no-install-recommends zbar-tools \
      && rm -rf /var/lib/apt/lists/*; \
    fi
# Optional static decoder, without the desktop multimedia dependency tree.
RUN if [ "$WITH_VIDEO" = "1" ] && [ "$WITH_AI_IMAGES" = "1" ]; then \
      pip install --no-cache-dir --only-binary=:all: imageio-ffmpeg==0.7.0 \
      && ln -s "$(python -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')" /usr/local/bin/ffmpeg \
      && ffmpeg -hide_banner -protocols | grep -q '  fd$'; \
    fi
RUN useradd --system --uid 10001 --home /app botuser \
    && mkdir -p /app/data && chown -R botuser:botuser /app
COPY --chown=botuser:botuser app/ /app/app/
USER botuser
CMD ["python", "-m", "app.main"]
