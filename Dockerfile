FROM python:3.12-slim
WORKDIR /app
COPY . .
ENV NO_BROWSER=1 PORT=8000
EXPOSE 8000
CMD ["python","app.py"]
