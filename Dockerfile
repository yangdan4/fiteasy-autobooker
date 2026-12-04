# Optional: container image of the control panel (Render uses render.yaml instead).
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY bot ./bot
COPY panel ./panel
ENV PORT=8000 TZ=Asia/Tokyo
EXPOSE 8000
CMD ["sh", "-c", "uvicorn panel.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
