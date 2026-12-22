# The reader image: layout detection, the second OCR, and the client of the page reader.
# Built by `leafproof setup`. The page reader itself runs in PaddlePaddle's own vLLM server image.
FROM python:3.11-slim

RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends libgomp1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# The Paddle wheel is 2 GB: a newer pip resumes a broken download instead of starting again.
RUN pip install --no-cache-dir "pip>=25.1"
ENV PIP_ROOT_USER_ACTION=ignore PIP_DEFAULT_TIMEOUT=60 PIP_RETRIES=10 PIP_RESUME_RETRIES=50

RUN --mount=type=cache,target=/root/.cache/pip \
    pip install "paddlepaddle-gpu==3.3.1" \
        --index-url https://www.paddlepaddle.org.cn/packages/stable/cu126/ \
        --extra-index-url https://pypi.org/simple
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install "paddleocr[doc-parser]==3.7.0" "paddlex==3.7.2"

ENV PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True PYTHONUNBUFFERED=1
