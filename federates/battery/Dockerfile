# battery/Dockerfile
FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Create mount points and mark them as volumes
RUN mkdir -p /data /app/meta_store

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# The contract, the battery model and the iterating federate live once, in
# federates/building_hems, and come in through the `hems` build context (set by the
# generated compose file; `--build-context` for a build by hand).
COPY --from=hems contract.py devices.py iterating.py ./
COPY main.py ./

# --- Test stage ---
FROM base AS test
RUN pip install --no-cache-dir pytest pytest-mock
COPY test_main.py .
RUN pytest --maxfail=1 --disable-warnings -v

# --- Final image ---
FROM base AS final
# Entry point - scenario and federate_name are appended by the generated
# compose file, which overrides nothing else about this command.
CMD ["python", "main.py"]

# --- Usage ---
# To run tests during build:
# docker build --build-context hems=../building_hems --target test -t battery-test .
# To build production image:
# docker build --build-context hems=../building_hems --target final -t battery-prod .
