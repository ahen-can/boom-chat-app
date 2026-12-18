FROM python:3.13-slim
WORKDIR /srv
COPY pyproject.toml ./
RUN pip install --no-cache-dir "mcp~=2.3.0" "psycopg[binary]~=3.3.10" "sqlglot~=30.41.0" "uvicorn[standard]~=0.58.0" "pytest~=9.2.0"
COPY *.py ./
COPY tests ./tests
EXPOSE 8001
CMD ["python", "server.py"]
