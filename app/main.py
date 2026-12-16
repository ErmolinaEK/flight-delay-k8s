"""KServe Open Inference Protocol, REST v2. One flight per request."""
from contextlib import asynccontextmanager
import json
import math
import os
import hashlib

from .features import route_rate
from pathlib import Path

import numpy as np
import onnx
from onnx.reference import ReferenceEvaluator
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

NAME = os.environ["MODEL_NAME"]
MODEL_PATH = Path(os.environ["MODEL_PATH"])
VERSION = os.environ["IMAGE_VERSION"]
MODEL_SHA = "13b9a1e865c12601c0ff7e4db2a8b4a628cde13d2f5b4766cc32f38a561419cf"
INPUT = {"name": "features", "datatype": "FP32", "shape": [1, 29]}
OUTPUT = {"name": "delay_probability", "datatype": "FP32", "shape": [1, 1]}
LIMIT = 65536
MAX_FLOAT = float(np.finfo(np.float32).max)


def predict(runner, row):
    x = np.asarray(row, dtype=np.float32).reshape(1, 29)
    y = runner.run(None, {"features": x})[0]
    value = y.item()
    if y.shape != (1, 1) or y.dtype != np.float32 or not 0 <= value <= 1:
        raise RuntimeError("Bad model output")
    return value


@asynccontextmanager
async def lifespan(app):
    raw = MODEL_PATH.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MODEL_SHA:
        raise RuntimeError("Model checksum mismatch")
    model = onnx.load_model_from_string(raw)
    onnx.checker.check_model(model)
    runner = ReferenceEvaluator(model)
    predict(runner, [0] * 29)
    app.state.runner = runner
    yield
    app.state.runner = None


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(HTTPException)
async def error(request, exc):
    return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)


def check_model(name, version):
    if name != NAME or version not in (None, VERSION):
        raise HTTPException(404, "Unknown model or version")


def ready():
    if getattr(app.state, "runner", None) is None:
        raise HTTPException(503, "Model unavailable")


@app.get("/v2")
async def server():
    return {"name": NAME, "version": VERSION + ".0.0", "extensions": ["redis_route_rate"]}


@app.get("/v2/health/live")
async def live():
    return {"live": True}


@app.get("/v2/health/ready")
async def server_ready():
    ready()
    return {"ready": True, "live": True}


@app.get("/v2/models/{name}/ready")
@app.get("/v2/models/{name}/versions/{version}/ready")
async def model_ready(name: str, version: str | None = None):
    check_model(name, version)
    ready()
    return {"name": NAME, "ready": True}


@app.get("/v2/models/{name}")
@app.get("/v2/models/{name}/versions/{version}")
async def metadata(name: str, version: str | None = None):
    check_model(name, version)
    return {"name": NAME, "versions": [VERSION], "platform": "onnx_onnxv1",
            "inputs": [INPUT], "outputs": [OUTPUT]}


def require(ok, message):
    if not ok:
        raise HTTPException(400, message)


def parameters(obj):
    params = obj.get("parameters", {})
    require(isinstance(params, dict) and all(
        type(v) in (str, bool, int) or (type(v) is float and math.isfinite(v))
        for v in params.values()), "Expected scalar parameters")


def validate(body):
    require(isinstance(body, dict), "Expected an object")
    require(isinstance(body.get("id", ""), str), "Expected a string id")
    body.get("id", "").encode("utf-8")
    parameters(body)
    inputs = body.get("inputs")
    require(isinstance(inputs, list) and len(inputs) == 1 and isinstance(inputs[0], dict),
            "Expected one input")
    item = inputs[0]
    parameters(item)
    shape = item.get("shape")
    require(item.get("name") == INPUT["name"] and item.get("datatype") == "FP32"
            and shape == INPUT["shape"] and all(type(x) is int for x in shape),
            "Expected features FP32 [1,29]")
    outputs = body.get("outputs", [{"name": OUTPUT["name"]}])
    require(isinstance(outputs, list) and len(outputs) == 1 and isinstance(outputs[0], dict)
            and outputs[0].get("name") == OUTPUT["name"], "Expected delay_probability")
    parameters(outputs[0])
    row = item.get("data")
    require(isinstance(row, list), "Expected array data")
    if len(row) == 1 and isinstance(row[0], list):
        row = row[0]
    require(len(row) == 29 and all(type(v) in (int, float) and -MAX_FLOAT <= v <= MAX_FLOAT
                                  for v in row), "Expected 29 finite FP32 numbers")
    return row


@app.post("/v2/models/{name}/infer")
@app.post("/v2/models/{name}/versions/{version}/infer")
async def infer(request: Request, name: str, version: str | None = None):
    check_model(name, version)
    ready()
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > LIMIT:
            raise HTTPException(413, "Request too large")
        raw.extend(chunk)
    try:
        body = json.loads(raw.decode("utf-8"))
        row = validate(body)
    except (ValueError, RecursionError, OverflowError):
        raise HTTPException(400, "Invalid JSON or encoding") from None
    params = body.get("parameters", {})
    if "feature_key" in params:
        # Column 13 is te_route_hour_arrdel15 in the original model schema.
        row[13] = await route_rate(params["feature_key"])
    probability = predict(app.state.runner, row)
    return {"model_name": NAME, "model_version": VERSION, "id": body.get("id", ""),
            "outputs": [{**OUTPUT, "data": [probability]}]}
