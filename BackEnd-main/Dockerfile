FROM python:3.11-slim

WORKDIR /app

# ติดตั้ง system dependencies ทั้งหมดที่จำเป็น
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    g++ \
    # สำหรับ lxml
    libxml2-dev \
    libxslt-dev \
    # สำหรับ psycopg2
    libpq-dev \
    # สำหรับ cryptography / pyOpenSSL
    libffi-dev \
    libssl-dev \
    # สำหรับ gevent
    libevent-dev \
    # สำหรับ libsass
    libsass-dev \
    # สำหรับ pyusb / pyserial
    libusb-1.0-0-dev \
    # utilities ทั่วไป
    curl \
    git \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

# อัปเกรด pip และติดตั้ง build tools ก่อน จากนั้นค่อย install packages
RUN pip install --no-cache-dir --upgrade pip setuptools wheel \
    && pip install --no-cache-dir -r requirements.txt

COPY . .

ENV FLASK_APP=app.py
ENV FLASK_ENV=development

EXPOSE 5000

CMD ["flask", "run", "--host=0.0.0.0", "--port=5000"]