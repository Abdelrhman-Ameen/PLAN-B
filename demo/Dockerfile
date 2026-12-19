FROM python:3.12-alpine

LABEL org.opencontainers.image.description="PLAN B stateless HTTP simulation"
WORKDIR /app
COPY app.py .
USER 65534:65534
EXPOSE 8080
ENTRYPOINT ["python", "-B", "app.py"]
