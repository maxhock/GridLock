FROM python:3.11-slim AS base

# Set working directory
WORKDIR /app

# Create mount points and mark them as volumes
RUN mkdir -p /config /data /app/generated

# Install omegaconf, pyyaml, pandas, and openpyxl for config parsing and Excel reading
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy all files from build context (respects .dockerignore)
COPY . .
# The load player's own profile reader, so composegen checks every profile the
# way the players will read it. It comes from the `house_player` build context
# (docker-compose.preflight.yaml, test.sh).
COPY --from=house_player src/profiles.py profiles.py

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
# docker build --target test -t composegen-test .
# To build production image:
# docker build --target final -t composegen-prod .
