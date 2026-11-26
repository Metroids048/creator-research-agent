"""Run an isolated OpenClaw model turn and preserve its native response."""

import json
from os import environ
from pathlib import Path
import subprocess


RUNTIME = Path(environ.get("CREATOR_OPENCLAW_RUNTIME", "/opt/oasn/platform/provider-runtime"))
ENTRY = RUNTIME / "lib/node_modules/openclaw/openclaw.mjs"
WRAPPER = Path(__file__).resolve().parent / "openagent/infer.mjs"

def version():
    return subprocess.check_output([str(RUNTIME / "bin/node"), str(ENTRY), "--version"], text=True).strip()


def infer(prompt, image_paths, packet):
    command = [str(RUNTIME / "bin/node"), str(WRAPPER), str(ENTRY),
               "infer", "model", "run", "--local", "--json"]
    for path in image_paths:
        command.extend(("--file", str(path)))
    returncode, error = None, None
    with ((packet / "模型回包.json").open("w", encoding="utf-8") as stdout,
          (packet / "模型错误.log").open("w", encoding="utf-8") as stderr):
        try:
            returncode = subprocess.run(
                command, input=prompt, text=True, stdout=stdout,
                stderr=stderr, timeout=720,
            ).returncode
        except subprocess.TimeoutExpired:
            error = "成稿调用超过 720 秒"
        except OSError as exc:
            error = str(exc)
    return returncode, error


def read_response(path):
    try:
        response = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(response, dict):
        return None
    if (response.get("ok") is True and response.get("capability") == "model.run"
            and response.get("transport") == "local" and response.get("model") and response.get("provider")):
        outputs = response.get("outputs")
        if not isinstance(outputs, list):
            return None
        parts = [item["text"].strip() for item in outputs
                 if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip()]
        return (response, "\n\n".join(parts)) if parts else None
    if response.get("status") != "ok" or not response.get("runId"):
        return None
    result = response.get("result")
    if not isinstance(result, dict) or result.get("meta", {}).get("aborted"):
        return None
    model = result.get("meta", {}).get("agentMeta", {}).get("model")
    payloads = result.get("payloads")
    if not model or not isinstance(payloads, list):
        return None
    parts = [item["text"].strip() for item in payloads
             if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip()]
    return ({**response, "model": model}, "\n\n".join(parts)) if parts else None


def markdown_answer(text):
    """Unwrap the model's single-field JSON response before Markdown validation."""
    try:
        payload = json.loads(text)
    except ValueError:
        return text
    if isinstance(payload, dict) and payload.keys() == {"report"} and isinstance(payload["report"], str):
        return payload["report"]
    return text
