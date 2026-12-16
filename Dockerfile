FROM ghcr.io/ermolinaek/flight-delay-oip@sha256:5949c8cb68c6f7815b144cd98a12fb52ae0bfd9b2607f09fd42c22c8e975df34 AS hw1
FROM python:3.12-slim-bookworm@sha256:1475c4f5b6bcb7d35e57661d6f5d7429ec4041275633c15f2b49350ac898276d
WORKDIR /service
COPY --from=hw1 /opt/packages /opt/packages
COPY app/*.py app/MODEL-LICENSE ./app/
ARG VERSION
RUN test "$VERSION" = 1 || test "$VERSION" = 2
ENV IMAGE_VERSION=$VERSION PYTHONPATH=/opt/packages PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
USER 10001:10001
EXPOSE 8080
CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8080","--no-access-log"]
