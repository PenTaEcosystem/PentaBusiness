FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
# pytest chỉ dùng khi phát triển, không đưa vào image chạy thật
RUN grep -v '^pytest' requirements.txt > runtime.txt && pip install --no-cache-dir -r runtime.txt
COPY *.py ./
RUN useradd --uid 10001 --no-create-home bridge && mkdir -p /data && chown bridge /data
USER bridge
EXPOSE 8100
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8100/health',timeout=4)"
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8100"]
