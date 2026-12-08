FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_ROOT_USER_ACTION=ignore
RUN pip install --no-cache-dir "python-telegram-bot[job-queue]" requests
COPY . .
CMD ["python", "bot.py"]
