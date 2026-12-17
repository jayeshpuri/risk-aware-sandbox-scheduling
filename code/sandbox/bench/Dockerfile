FROM python:3.12-slim

WORKDIR /bench

COPY requirements.txt /bench/requirements.txt
RUN pip install --no-cache-dir -r /bench/requirements.txt

COPY . /bench

CMD ["python", "run_bench.py", "--mode", "both"]
