# Build context = repo root (PROJECT_BLUEPRINT §11.5):
#   docker build -f components/c2-intent-classifier/Dockerfile .
# Model weights are not in Git (K29). Before building, place them locally:
#   models/classifier/model.safetensors   (Drive, see models/README.md)
#   models/embedder/                      (python scripts/download_embedder.py)
# or mount them at runtime over /app/models.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 ANONYMIZED_TELEMETRY=False

WORKDIR /app
RUN useradd --create-home --uid 1000 c2

# CPU-only torch first, so the image does not pull CUDA wheels (NFR6).
RUN pip install --index-url https://download.pytorch.org/whl/cpu "torch>=2.2"

COPY components/c2-intent-classifier/pyproject.toml components/c2-intent-classifier/setup.py /app/
COPY components/c2-intent-classifier/src /app/src
RUN pip install -e "/app[similarity]"

COPY --chown=c2:c2 components/c2-intent-classifier/configs /app/configs
# Only what the service loads; models/classifier_v1 (archived, 438 MB) stays out of the image.
COPY --chown=c2:c2 components/c2-intent-classifier/models/manifest.json /app/models/manifest.json
COPY --chown=c2:c2 components/c2-intent-classifier/models/classifier /app/models/classifier
COPY --chown=c2:c2 components/c2-intent-classifier/models/embedder /app/models/embedder
COPY --chown=c2:c2 components/c2-intent-classifier/demo /app/demo
# Store maintenance inside the container (populate_chroma, add_examples), see INTEGRATION.md §5.
COPY --chown=c2:c2 components/c2-intent-classifier/scripts /app/scripts

# Only /data needs to be writable. A recursive chown of /app would store a second copy
# of every model file in a new layer (+530 MB), so the files are copied with --chown instead.
RUN mkdir -p /data/chroma && chown -R c2:c2 /data
USER c2

ENV MG_OUTBOX_PATH=/data/c2.db \
    C2_CHROMA_DIR=/data/chroma \
    C2_CLASSIFIER_CHECKPOINT_PATH=/app/models/classifier \
    C2_EMBEDDING_MODEL=/app/models/embedder \
    C2_THRESHOLDS_FILE=/app/configs/thresholds.yaml \
    C2_ALLOW_UNAUTHENTICATED=false \
    C2_DEV_UI=false \
    C2_PORT=8002

EXPOSE 8002
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/health')"

CMD ["python", "-m", "c2.main"]
