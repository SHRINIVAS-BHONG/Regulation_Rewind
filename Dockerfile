FROM python:3.13-slim
WORKDIR /app
RUN useradd --create-home app
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
# The model is part of the image, so starting needs no download.
ENV STRATA_MODEL_CACHE=/app/models
COPY regulation_rewind/__init__.py regulation_rewind/embed.py ./regulation_rewind/
RUN python -c "from regulation_rewind import embed; embed.query('download')"
ENV HF_HUB_OFFLINE=1
COPY regulation_rewind ./regulation_rewind/
RUN mkdir data && chown app data
USER app
EXPOSE 8020
HEALTHCHECK --start-period=60s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8020/api/about')"
CMD ["python", "-m", "regulation_rewind", "serve", "--host", "0.0.0.0"]
