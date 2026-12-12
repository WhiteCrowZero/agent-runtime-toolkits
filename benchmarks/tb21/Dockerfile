# Prepare the dependencies from log-summary-date-ranges/tests/test.sh once.
# The grader receives the original tests and the submitted CSV at run time.
FROM alexgshaw/log-summary-date-ranges@sha256:cbeb6ba905c2fec294f16cd5e16e3ea7f2e04d38ac2484d51a11de262aa7dc51
RUN python -m pip install --no-cache-dir --only-binary=:all: \
    pytest==8.4.1 pytest-json-ctrf==0.3.5
