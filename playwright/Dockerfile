FROM mcr.microsoft.com/playwright:v1.58.0-noble@sha256:35c7d48b4ccaf3aca5018f5f1bf7f50c7da7d61d176c530741f4f2e9ca336c34
# Package version MUST match the image tag above — Playwright server/client
# wire format changes between minor releases. Bump both together (and the
# digest), then: docker compose build playwright
#
# PIN TO OPEN WEBUI'S CLIENT, NOT TO THE NEWEST RELEASE. The client half of
# this pair is the `playwright` Python package baked into the open-webui image,
# which we do not control. On 2026-11-22 this file said 1.60.0 while open-webui
# shipped 1.58.0, and every web search failed:
#
#   BrowserType.connect: WebSocket error: ws://playwright:3000/
#   428 Precondition Required -- "Playwright version mismatch"
#
# SearXNG was returning results the whole time; the failure was Open WebUI
# fetching the result pages, so search looked broken end to end.
#
# Before changing this, read the client version out of the running container
# and match it exactly:
#   docker exec open-webui pip show playwright | grep -i version
# After an open-webui image bump, re-check it -- a newer open-webui may move
# the client and silently break search again.
RUN npm install -g playwright@1.58.0
