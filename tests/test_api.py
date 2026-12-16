"""Black-box tests against a running server. Python standard library only."""
import copy
import http.client
import json
import math
import os
from pathlib import Path
import random
import unittest

HOST = os.getenv("TARGET", "127.0.0.1:8080")
BASE = "/v2/models/flight-delay"
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def query(path, data=None, status=200):
    con = http.client.HTTPConnection(HOST, timeout=10)
    if data is not None and not isinstance(data, bytes):
        data = json.dumps(data).encode()
    try:
        con.request("GET" if data is None else "POST", path, data, {"Content-Type": "application/json"})
        response = con.getresponse()
        obj = json.loads(response.read())
        assert response.status == status, (path, status, response.status, obj)
        if status >= 400:
            assert isinstance(obj["error"], str) and obj["error"]
        return obj
    finally:
        con.close()


class Contract(unittest.TestCase):
    def setUp(self):
        self.body = json.loads((EXAMPLES / "morning.json").read_text())

    def test_metadata(self):
        self.assertTrue(query("/v2/health/live")["live"])
        self.assertTrue(query("/v2/health/ready")["ready"])
        self.assertIsInstance(query("/v2")["extensions"], list)
        for path in (BASE, BASE + "/versions/1"):
            self.assertTrue(query(path + "/ready")["ready"])
            info = query(path)
            self.assertEqual(info["name"], "flight-delay")
            self.assertEqual(info["versions"], ["1"])
            self.assertEqual(info["inputs"], [{"name":"features","datatype":"FP32","shape":[1,29]}])
            self.assertEqual(info["outputs"], [{"name":"delay_probability","datatype":"FP32","shape":[1,1]}])

    def test_reference_values(self):
        for example, expected in [("morning", 0.09554335), ("evening", 0.26678538)]:
            data = json.loads((EXAMPLES / f"{example}.json").read_text())
            result = query(BASE + "/infer", data)
            self.assertEqual(result["id"], example)
            self.assertAlmostEqual(result["outputs"][0]["data"][0], expected, places=6)
            item = data["inputs"][0]
            item["data"] = [item["data"]]
            data["outputs"] = [{"name": "delay_probability", "parameters": {}}]
            data["parameters"] = {"test": True}
            self.assertEqual(result, query(BASE + "/versions/1/infer", data))

    def test_metadata_driven(self):
        rng = random.Random(767)
        meta = query(BASE)
        inp, out = meta["inputs"][0], meta["outputs"][0]
        n = math.prod(inp["shape"])
        for i in range(300):
            values = [rng.uniform(-1e4, 1e4) for _ in range(n)]
            if i < 3:
                values = [[0, 3.4028234e38, -3.4028234e38][i]] * n
            request = {"inputs": [{**inp, "data": values}]}
            response = query(BASE + "/infer", request)
            self.assertEqual(response["model_name"], meta["name"])
            self.assertEqual(response["model_version"], "1")
            output, = response["outputs"]
            self.assertEqual({k:output[k] for k in out}, out)
            self.assertEqual(len(output["data"]), math.prod(out["shape"]))
            self.assertTrue(0 <= output["data"][0] <= 1)

    def test_errors(self):
        path = BASE + "/infer"
        for data in [b"oops", b"\xff", b"[" * 2000, b"null", {}, [], {"inputs":[]},
                     {**self.body, "outputs":[{"name":"bad"}]}, {**self.body, "id":12},
                     {**self.body, "parameters":None}, {**self.body, "id":"\ud800"}]:
            query(path, data, 400)
        for k, values in {"shape":[[1,28], [True,29], [1.0,29], [-1,29], [29], {}],
                          "datatype":["INT32",None], "name":["wrong"],
                          "data":[None, [1]*30, [1]*28, [[1]*29, []]]}.items():
            for value in values:
                arg = copy.deepcopy(self.body)
                arg["inputs"][0][k] = value
                query(path, arg, 400)
        for v in [True, None, "1", {}, [], 1e80, float("nan"), float("inf")]:
            arg = copy.deepcopy(self.body)
            arg["inputs"][0]["data"][0] = v
            query(path, arg, 400)
        query(path, b"x"*65537, 413)
        for p in (BASE+"/versions/9", "/v2/models/unknown"):
            query(p, status=404)
            query(p+"/ready", status=404)
            query(p+"/infer", self.body, 404)
        query(path, self.body)
