# Intake container for Azure Container Apps.
# Builds only the application code; secrets never go in the image
# (the webhook secret comes from Key Vault at runtime).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install . && rm -rf /root/.cache

# Run as an unprivileged user, never root.
RUN useradd --create-home --uid 10001 appuser && mkdir -p /app/data && chown appuser /app/data
USER appuser

EXPOSE 8000
CMD ["uvicorn", "grizzly_review.intake.app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
