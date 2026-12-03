# building_hems/Dockerfile
FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Create mount points and mark them as volumes
RUN mkdir -p /data /app/meta_store

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# The HEMS and everything it is made of. The playground (playground/) stays out of the image.
COPY main.py adapters.py contract.py hems.py iterating.py steplog.py strategy.py ./

# --- Test stage ---
FROM base AS test
RUN pip install --no-cache-dir pytest pytest-mock
# The playground's tests run here too, flat next to the modules they import.
COPY devices.py test_*.py ./
COPY playground/*.py ./
RUN pytest --maxfail=1 --disable-warnings -v

# --- Final image ---
FROM base AS final
# Entry point - scenario and federate_name are appended by the generated
# compose file, which overrides nothing else about this command.
CMD ["python", "main.py"]

# --- Usage ---
# To run tests during build:
# docker build --target test -t building_hems-test .
# To build production image:
# docker build --target final -t building_hems-prod .
