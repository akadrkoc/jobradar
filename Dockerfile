# Two stages: the first installs the dependencies with uv, the second only
# copies the result, so build tools do not end up in the final image.

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.21 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first: this layer is reused until the lock file changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY README.md LICENSE ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable


FROM python:3.12-slim
RUN useradd --create-home --uid 1000 jobradar
WORKDIR /app
COPY --from=build /app/.venv /app/.venv
COPY config ./config
RUN mkdir data && chown jobradar:jobradar data

ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
# Never run as root inside the container.
USER jobradar

ENTRYPOINT ["jobradar"]
CMD ["--help"]
