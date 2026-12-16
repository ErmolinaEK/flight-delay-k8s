"""Acceptance checks for a disposable namespace in a test cluster."""
import json
import math
import os
import re
import subprocess as sp
import sys
import time
import threading
import urllib.request as http
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path

import yaml

os.chdir(Path(__file__).resolve().parents[1])
cfg = yaml.safe_load(Path("check.yaml").read_text())
ns = "flight-hw2-" + uuid.uuid4().hex[:8]
kubectl = ["kubectl", "-n", ns]
roll = cfg["rollout"]
hpa = cfg["hpa"]
db = cfg["database"]
name = cfg["model_name"]
port = cfg["port"]
sample = Path(cfg["request"]).read_text()
labels = "app=inference"


def k(*args):
    return sp.check_output(kubectl + list(args), text=True, timeout=220).strip()


def get(*args):
    return json.loads(k("get", *args, "-o", "json"))


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def wait_count(n, seconds=150, exclude=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        d = get("deploy/inference")
        pods = get("pods", "-l", labels)["items"]
        ready = [p for p in pods if not p["metadata"].get("deletionTimestamp") and
                 any(c["type"] == "Ready" and c["status"] == "True"
                     for c in p["status"].get("conditions", []))]
        if (d["spec"]["replicas"] == n == d["status"].get("readyReplicas")
                and len(ready) == n and all(p["metadata"]["uid"] != exclude for p in ready)):
            return ready
        time.sleep(3)
    raise RuntimeError(f"Expected {n} ready pods within {seconds}s")


def rollout():
    print(k("rollout", "status", "deployment/inference", "--timeout=150s"))
    return wait_count(2)


@contextmanager
def forward():
    child = sp.Popen(kubectl + ["port-forward", "--address", "127.0.0.1",
                                "service/inference", f":{port}", "--pod-running-timeout=40s"],
                     stdout=sp.PIPE, text=True)
    try:
        line = child.stdout.readline()
        match = re.search(r"127[.]0[.]0[.]1:(\d+)", line)
        check(match, f"Port forwarding failed: {line}")
        threading.Thread(target=lambda: list(child.stdout), daemon=True).start()
        yield "127.0.0.1:" + match.group(1)
    finally:
        child.terminate()
        child.wait(timeout=10)


def call(host, path, body=None):
    req = http.Request(f"{cfg['transport']}://{host}{path}",
                       data=body.encode() if body else None,
                       headers={"Content-Type": "application/json"})
    with http.urlopen(req, timeout=10) as res:
        return json.load(res)


def predict(host, model, body):
    out = call(host, cfg["inference_path"].format(model_name=model), body)
    check(out["model_name"] == model, "Inference model name mismatch")
    return out["outputs"][0]["data"][0]


def close(value, expected):
    check(math.isclose(value, expected, abs_tol=1e-6), f"{value} != {expected}")


def metadata(model, version):
    with forward() as host:
        server = call(host, "/v2")
        meta = call(host, cfg["metadata_path"].format(model_name=model))
        check(server["name"] == meta["name"] == model, "Incorrect model name")
        check(meta["versions"] == [version] and server["version"] == version + ".0.0",
              "Version mismatch")
        prob = predict(host, model, sample)
        close(prob, db["initial_probability"])
        print(f"- Port-forward: {model}, server {server['version']}, model {version}, p={prob:.8f}")


# Execute in each replica. Check the actual mount, checksum and prediction.
INSPECT = """
import hashlib, json, os, pathlib, sys, urllib.request as http
model, version, path, body = sys.argv[1:]
assert os.environ['MODEL_NAME'] == model and os.environ['MODEL_PATH'] == path
file = pathlib.Path(path)
mount = [r.split() for r in open('/proc/self/mountinfo') if r.split()[4] == str(file.parent)]
assert 'ro' in mount[-1][5].split(',')
base = 'http://127.0.0.1:8080/v2/models/' + model
assert json.load(http.urlopen(base,timeout=5))['versions'] == [version]
req = http.Request(base+'/infer',data=body.encode(),headers={'Content-Type':'application/json'})
result = json.load(http.urlopen(req,timeout=5))
assert result['model_name'] == model and result['model_version'] == version
print(json.dumps([hashlib.sha256(file.read_bytes()).hexdigest(), file.stat().st_mtime_ns,
                  result['outputs'][0]['data'][0]]))
"""


def inspect(pods, model, version, body, expected):
    path = get("cm/inference-config")["data"]["MODEL_PATH"]
    for pod in pods:
        p = pod["metadata"]["name"]
        digest, stamp, prob = json.loads(k("exec", p, "-c", "inference", "--", "python",
                                          "-c", INSPECT, model, version, path, body))
        check(digest == "13b9a1e865c12601c0ff7e4db2a8b4a628cde13d2f5b4766cc32f38a561419cf",
              "Unexpected model file")
        close(prob, expected)
        print(f"- {p}: {model} v{version}, p={prob:.8f}, ro, mtime_ns={stamp}")
        check(stamp == initial_stamp, "Model file was rewritten")


def db_set(value):
    cmd = 'redis-cli --user "$DB_USERNAME" SET "$1" "$2"'
    check(k("exec", "deploy/features", "--", "sh", "-ec", cmd, "redis",
            db["key"], value) == "OK", "Redis update failed")


def rename(new_name):
    k("patch", "configmap/inference-config", "--type=merge", "-p",
      json.dumps({"data": {"MODEL_NAME": new_name}}))
    k("rollout", "restart", "deployment/inference")
    pods = rollout()
    metadata(new_name, "1")
    inspect(pods, new_name, "1", sample, db["initial_probability"])


def load_test():
    wait_count(hpa["min_replicas"])
    url = f"http://inference:{port}" + cfg["inference_path"].format(model_name=name)
    script = """
import concurrent.futures, json, sys, time, urllib.request as http
url, body, clients = sys.argv[1:]
deadline = time.monotonic() + 240
def worker(i):
    n = 0
    while time.monotonic() < deadline:
        request = http.Request(url, data=body.encode(), headers={'Content-Type':'application/json'})
        out = json.load(http.urlopen(request, timeout=10))
        assert 0 < out['outputs'][0]['data'][0] < 1
        n += 1
        if n == 1: print('worker', i, 'received prediction', flush=True)
with concurrent.futures.ThreadPoolExecutor(int(clients)) as pool:
    list(pool.map(worker, range(int(clients))))
"""
    k("run", "load", "--restart=Never", "--image="+roll["image_v1"], "--command", "--",
      "python", "-c", script, url, sample, str(hpa["clients"]))
    try:
        k("wait", "--for=condition=Ready", "pod/load", "--timeout=60s")
        time.sleep(5)
        check("received prediction" in k("logs", "load"), "Load requests failed")
        busy = wait_count(hpa["max_replicas"], hpa["scale_up_timeout_seconds"])
        print("- Under load:", k("get", "hpa/inference", "--no-headers"))
        print(k("top", "pods", "-l", labels))
        inspect(busy, name, "1", sample, db["initial_probability"])
    finally:
        k("delete", "pod/load", "--wait=false")
    idle = wait_count(hpa["min_replicas"], hpa["scale_down_timeout_seconds"])
    print("- After load:", k("get", "hpa/inference", "--no-headers"))
    inspect(idle, name, "1", sample, db["initial_probability"])
    print("- PASS HPA 2 -> 3 -> 2")


def acceptance():
    global initial_stamp
    print(k("apply", "-f", "k8s/"))
    for job in ("feature-credentials", "model-download"):
        print(k("wait", "--for=condition=complete", "job/"+job, "--timeout=150s"))
    print(k("rollout", "status", "deployment/features", "--timeout=150s"))
    pods = rollout()
    print(k("get", "pod,svc,hpa,job,pvc"))
    deploy = get("deploy/inference")
    spec = deploy["spec"]["template"]["spec"]
    c = spec["containers"][0]
    check(c["image"] == roll["image_v1"] and "@sha256:" in c["image"], "Image pin")
    for group in ("requests", "limits"):
        check(all(c["resources"][group].get(x) for x in ("cpu", "memory")), "Resources")
    for field in ("MODEL_NAME", "MODEL_PATH"):
        ref = next(x for x in c["env"] if x["name"] == field)["valueFrom"]["configMapKeyRef"]
        check(ref == {"key": field, "name": "inference-config"}, "ConfigMap ref")
    for field in ("DB_USERNAME", "DB_PASSWORD"):
        ref = next(x for x in c["env"] if x["name"] == field)["valueFrom"]["secretKeyRef"]
        check(ref["name"] == db["secret"], "Secret ref")
    check(c["readinessProbe"] and c["livenessProbe"], "Missing probes")
    check(get("service/inference")["spec"]["type"] == "ClusterIP", "Service")
    check(get("pvc/inference-data")["status"]["phase"] == "Bound", "PVC")
    old_job = get("job/model-download")
    print(k("logs", "job/model-download"))
    old = pods[0]["metadata"]
    initial_stamp = int(k("exec",old["name"],"-c","inference","--","python","-c",
                           "import os; print(os.stat(os.environ['MODEL_PATH']).st_mtime_ns)"))
    inspect(pods, name, "1", sample, db["initial_probability"])
    print("- PASS two ready replicas and read-only PVC")
    dns = f"http://inference.{ns}.svc:{port}" + cfg["inference_path"].format(model_name=name)
    probe = """import json,sys,urllib.request as u
req=u.Request(sys.argv[1],data=sys.argv[2].encode(),headers={'Content-Type':'application/json'})
print(json.load(u.urlopen(req,timeout=10))['outputs'][0]['data'][0])"""
    k("run", "dns-test", "--restart=Never", "--image="+roll["image_v1"], "--command",
      "--", "python", "-c", probe, dns, sample)
    k("wait", "--for=jsonpath={.status.phase}=Succeeded", "pod/dns-test", "--timeout=60s")
    close(float(k("logs","dns-test")),db["initial_probability"])
    print("- PASS DNS", dns)
    metadata(name, "1")
    with forward() as host:
        sp.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
               env={**os.environ, "TARGET":host}, check=True, timeout=90)
    print("- PASS OIP including 300 randomized/boundary requests")
    print(k("delete", "pod/"+old["name"], "--timeout=60s"))
    pods = wait_count(2, exclude=old["uid"])
    inspect(pods, name, "1", sample, db["initial_probability"])
    new_job = get("job/model-download")
    check(old_job["metadata"]["uid"] == new_job["metadata"]["uid"] and
          old_job["status"]["completionTime"] == new_job["status"]["completionTime"]
          and new_job["status"]["succeeded"] == 1, "Job ran again")
    print("- PASS replacement pod, same model and completed Job")
    rename(name + "-test")
    rename(name)
    print("- PASS ConfigMap rename and restore")
    k("set", "image", "deployment/inference", roll["container"]+"="+roll["image_v2"])
    pods = rollout()
    metadata(name, "2")
    inspect(pods, name, "2", sample, db["initial_probability"])
    print(k("rollout", "undo", "deployment/inference"))
    pods = rollout()
    metadata(name, "1")
    inspect(pods, name, "1", sample, db["initial_probability"])
    print("- PASS rollout and undo 1 -> 2 -> 1")
    request = Path(db["request"]).read_text()
    with forward() as host:
        try:
            for stage in ("initial", "updated"):
                db_set(db[stage+"_value"])
                result = predict(host, name, request)
                close(result, db[stage+"_probability"])
                print(f"- Redis {db['key']}={db[stage+'_value']} -> p={result:.8f}")
                inspect(pods, name, "1", request, result)
        finally:
            db_set(db["initial_value"])
    print("- PASS same request, two Redis values, both replicas")
    load_test()


def main():
    print("## Flight Delay · Kubernetes acceptance")
    print("- Context:", sp.check_output(["kubectl","config","current-context"],text=True).strip())
    sp.run(["kubectl", "auth", "can-i", "*", "*", "--all-namespaces"], check=True)
    sp.run(["kubectl", "auth", "can-i", "create", "namespaces"], check=True)
    sp.run(["kubectl", "create", "namespace", ns], check=True)
    try:
        acceptance()
        print("- PASS all scenarios")
    except Exception:
        for args in [("get","pod,svc,hpa,pvc,job","-o","wide"),("describe","hpa/inference"),
                     ("get","events","--sort-by=.metadata.creationTimestamp"),
                     ("logs","job/feature-credentials"),("logs","job/model-download"),
                     ("logs","deploy/features"),("logs","deploy/inference","-c","inference"),
                     ("logs","load"),("logs","dns-test")]:
            with suppress(Exception):
                print(k(*args)[-6000:])
        raise
    finally:
        k("delete", "namespace", ns, "--wait=false")


if __name__ == "__main__":
    main()
