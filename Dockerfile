FROM python:3.12-slim
WORKDIR /app
COPY requirements.lock .
# The reviewer is CPU-only. Preinstalling the CPU wheel prevents pip from
# resolving PyTorch's multi-gigabyte CUDA dependency set on Linux.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.15.0+cpu \
    && pip install --no-cache-dir -r requirements.lock
COPY backend ./backend
COPY scripts ./scripts
RUN useradd --create-home reviewer && mkdir -p /app/.cache/models && chown -R reviewer:reviewer /app
USER reviewer
ENV MODEL_CACHE=/app/.cache/models
RUN python -m backend.memory.local_embedder --download
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["python", "-m", "uvicorn", "backend.api.webhook:app", "--host", "0.0.0.0", "--port", "8000"]
