FROM python:3.12.13-bookworm
RUN pip install --no-cache-dir freehand-ai==0.1.6 && mkdir -p /home/lab /run/lab /work && chown 10001:10001 /home/lab /run/lab /work
COPY model.py /opt/model.py
COPY runner.py /opt/runner.py
COPY --chmod=755 morrow-tool /usr/local/bin/morrow-tool
USER 10001:10001
ENV HOME=/home/lab PYTHONDONTWRITEBYTECODE=1
WORKDIR /home/lab
CMD ["python", "/opt/runner.py"]
