FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    BRAZE_HOST=0.0.0.0 \
    BRAZE_PORT=8000

WORKDIR /app

COPY pyproject.toml requirements.txt README.md ./
COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests

EXPOSE 8000

CMD ["python3", "-m", "braze_alloy_query.server"]
