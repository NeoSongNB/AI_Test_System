ARG PYTHON_IMAGE=python:3.13-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 project-b \
    && install -d -o project-b -g project-b /var/lib/project-b
COPY alembic.ini .
COPY migrations/ migrations/
COPY project_b/ project_b/
COPY examples/seven_dimensions/web/ examples/seven_dimensions/web/
COPY sdk/python/src/ sdk/python/src/
USER project-b
EXPOSE 8765
CMD ["uvicorn", "project_b.web:create_app", "--factory", "--host", "0.0.0.0", "--port", "8765", "--no-access-log"]
