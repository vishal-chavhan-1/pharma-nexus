FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 5000
CMD ["sh", "-c", "flask --app app init-db && flask --app app seed && gunicorn --bind 0.0.0.0:5000 app:app"]
