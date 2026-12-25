FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY locustfile.py ./locustfile.py
COPY tests ./tests
COPY pytest.ini ./pytest.ini
COPY Caddyfile ./Caddyfile

ENV PYTHONUNBUFFERED=1

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
