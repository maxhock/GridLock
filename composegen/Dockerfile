FROM python:3.11-slim AS base

# Set working directory
WORKDIR /app

# Create mount points and mark them as volumes
RUN mkdir -p /config /data /app/generated

# Install omegaconf, pyyaml, pandas, and openpyxl for config parsing and Excel reading
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The equivalent-cube generator for an ochre-house given as `rc:` lives with the OCHRE
# federate, where its constants are measured against OCHRE. It comes in through the
# `ochre_house` build context (docker-compose.preflight.yaml, test.sh) and is stdlib only.
COPY --from=ochre_house rc_cube.py rc_cube_template.xml ./

# Copy all files from build context (respects .dockerignore)
COPY . .

# --- Test stage ---
FROM base AS test
RUN pip install --no-cache-dir pytest pytest-mock
RUN pytest --maxfail=1 --disable-warnings -v

# --- Final image ---
FROM base AS final
# base's blanket `COPY . .` (needed so the test stage can see the tests)
# also picks them up here; drop them so they don't ship in the production image.
RUN rm -f test_*.py
# Inform users: /config must be mounted at runtime
ENTRYPOINT ["python", "main.py"]

# --- Usage ---
# To run tests during build:
# docker build --build-context ochre_house=../federates/ochre_house --target test -t composegen-test .
# To build production image:
# docker build --build-context ochre_house=../federates/ochre_house --target final -t composegen-prod .
