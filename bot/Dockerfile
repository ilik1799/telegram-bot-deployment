FROM python:3.15.2-slim-bookworm
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && useradd --uid 10001 --create-home bot \
 && install -d -o bot -g bot /app/runtime
COPY --chmod=0644 bot.py /app/bot.py
USER bot
WORKDIR /app/runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python", "/app/bot.py"]
