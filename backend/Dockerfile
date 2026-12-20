FROM python:3.13-slim
WORKDIR /srv
# Node runs the web page's logic tests, so `pytest` alone covers every test (FR-034, D51).
RUN apt-get update && apt-get install -y --no-install-recommends nodejs && rm -rf /var/lib/apt/lists/*
# Packages first, against an empty stub of the app package: this layer depends only on
# pyproject.toml, so Docker reuses it when the code changes and a rebuild takes seconds.
# The editable install points Python at /srv/app, so the real code copied below is used.
COPY pyproject.toml ./
RUN mkdir app && touch app/__init__.py && pip install --no-cache-dir -e ".[test]"
COPY app ./app
COPY tests ./tests
COPY demo ./demo
EXPOSE 8000
# app.serve wraps uvicorn so runs stop as soon as a stop signal arrives (D59).
CMD ["python", "-m", "app.serve"]
