FROM python:3.13-alpine
RUN apk add --no-cache tzdata && pip install --no-cache-dir "PyJWT[crypto]==2.10.1"
WORKDIR /app
COPY server.py index.html sw.js CHANGELOG.md ./
COPY static ./static
CMD ["python", "-u", "server.py"]
