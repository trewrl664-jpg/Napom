FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_ROOT_USER_ACTION=ignore PIP_NO_CACHE_DIR=1
COPY requirements.txt .
RUN pip install --no-cache-dir "python-telegram-bot[job-queue]" pyTelegramBotAPI "aiogram>=3.0.0" requests tzdata
COPY . .
CMD ["python", "bot.py"]
