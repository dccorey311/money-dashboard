FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0 PORT=8091 MONEY_DATA=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY moneydash moneydash
# The volume takes its owner from this folder, so the app can write without being root.
RUN useradd --uid 10001 --no-create-home app && mkdir /data && chown app /data && chmod 700 /data
USER app
VOLUME /data
EXPOSE 8091
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8091/health', timeout=4)"]
CMD ["python", "-m", "moneydash.web"]
