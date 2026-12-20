FROM python:3.12-slim
WORKDIR /app
COPY . .
RUN pip install -r requirements.txt
CMD ["gunicorn", "sawitku.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "9", "--worker-class", "gthread", "--threads", "4"]
