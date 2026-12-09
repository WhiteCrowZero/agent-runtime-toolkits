ARG verifier_base
FROM ${verifier_base}
ARG task_name

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
COPY verifier.lock /tests/verifier.lock
RUN --mount=type=bind,source=wheels,target=/wheelhouse \
    python3 -m pip install --no-index --find-links=/wheelhouse --require-hashes -r /tests/verifier.lock

COPY --chmod=755 test.sh /tests/test.sh
COPY ${task_name}/test_outputs.py /tests/test_outputs.py
WORKDIR /app
