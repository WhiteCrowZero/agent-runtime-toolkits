FROM node:22.22.3-bookworm-slim
COPY node_modules /opt/harness-agents/node_modules
ENV PATH=/opt/harness-agents/node_modules/.bin:$PATH
WORKDIR /workspace
RUN test "$(node --version)" = v22.22.3 \
 && test "$(opencode --version)" = 1.19.6 \
 && test "$(pi --version)" = 0.85.1
