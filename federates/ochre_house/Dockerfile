# ochre_house/Dockerfile
FROM python:3.11-slim AS base

# 1. Python-specific optimizations
ENV MPLBACKEND=Agg \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Set working directory
WORKDIR /app

# Create mount points and mark them as volumes
RUN mkdir -p /data /app/meta_store

# OCHRE's package __init__ imports its own tkinter GUI module unconditionally, so
# the shared library has to exist even though nothing here opens a window.
RUN apt-get update && apt-get install -y --no-install-recommends libtk8.6 \
    && rm -rf /var/lib/apt/lists/*

# Install dependencies
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Copy application code
# The contract and the iterating federate live once, in federates/building_hems, and
# come in through the `hems` build context (the generated compose file sets it;
# `--build-context` for a build by hand).
COPY --from=hems contract.py iterating.py ./
COPY main.py ./

# --- Test stage ---
FROM base AS test
RUN pip install --no-cache-dir pytest pytest-mock
# The equivalent-cube generator is only run by tests here (composegen will take it
# through a build context), so it stays out of the final image.
COPY rc_cube.py rc_cube_template.xml ./
COPY test_*.py ./
RUN pytest --maxfail=1 --disable-warnings -v

# --- Final image ---
FROM base AS final
# Entry point - scenario and federate_name are appended by the generated
# compose file, which overrides nothing else about this command.
CMD ["python", "main.py"]

# --- Usage ---
# To run tests during build:
# docker build --build-context hems=../building_hems --target test -t ochre_house-test .
# To build production image:
# docker build --build-context hems=../building_hems --target final -t ochre_house-prod .
