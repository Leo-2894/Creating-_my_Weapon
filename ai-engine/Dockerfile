FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
# 금액 기록을 두는 곳. 여기에 볼륨을 붙여야 컨테이너를 다시 만들어도 이어진다
RUN mkdir /data && chown nobody /data
ENV PYTHONUNBUFFERED=1 USAGE_DIR=/data
EXPOSE 8000
USER nobody
CMD ["python", "-m", "app.main"]
