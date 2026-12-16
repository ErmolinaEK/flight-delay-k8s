"""Run only in a dedicated test cluster. Creates its own disposable namespace."""
import json
import subprocess as sp
import uuid
from pathlib import Path
import yaml

cfg = yaml.safe_load(Path("check.yaml").read_text())
ns = "flight-hw2-" + uuid.uuid4().hex[:8]
def k(*args):
    return sp.check_output(["kubectl", "-n", ns, *args], text=True, timeout=220).strip()

def main():
    sp.run(["kubectl", "auth", "can-i", "*", "*", "--all-namespaces"], check=True)
    sp.run(["kubectl", "create", "namespace", ns], check=True)
    print(k("apply", "-f", "k8s/"))
    for job in ("feature-credentials", "model-download"):
        print(k("wait", "--for=condition=complete", "job/"+job, "--timeout=150s"))
    for dep in ("features", "inference"):
        print(k("rollout", "status", "deployment/"+dep, "--timeout=150s"))
    print(k("get","pod,svc,hpa,job,pvc"))

if __name__ == "__main__":
    main()
