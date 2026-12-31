"""R370. Stdio handoff coordinator. Log denials separately from cluster requests."""

import json
import subprocess
import time

if __package__:
    from scripts import receipt_gate as gate
else:
    import receipt_gate as gate


def response(text, error=False):
    return {"isError": error, "content": [{"type": "text", "text": text}]}


def message(error):
    return str(error)[:850] if isinstance(error, ValueError) else "Read unavailable"


def dispatch(folder, arm, params, query):
    arrived = time.time_ns()
    try:
        with gate.serial(folder):
            return handle(folder, arm, params, query, arrived)
    except ValueError as e:
        return response(str(e), True)


def handle(folder, arm, params, query, arrived):
    method = params.get("name")
    form = params.get("arguments", {})
    event = {
        "arrived": arrived,
        "method": method,
        "index": None,
        "permit": gate.sha(form.get("permit", ""))
        if isinstance(form.get("permit"), str)
        else None,
        "args": gate.sha(json.dumps(form, ensure_ascii=False, sort_keys=True)),
    }
    try:
        gate.check(not (folder / "end").exists(), "Session already closed.")
        if method == "record":
            result = response(gate.record(folder, arm, form))
        else:
            gate.check(method == "inspect", "Unexpected method.")
            gate.allow(folder, arm, form)
            original = {k: v for k, v in form.items() if k != "permit"}
            began = time.time_ns()
            try:
                result = response(query(original))
            except (
                ValueError,
                OSError,
                KeyError,
                IndexError,
                TypeError,
                subprocess.SubprocessError,
            ) as e:
                result = response(message(e), True)
            d = folder / "transport"
            d.mkdir(exist_ok=True)
            number = len(list(d.glob("*.json"))) + 1
            command = original.get("command", "").split()
            body = result["content"][0]["text"]
            packet = {
                "began": began,
                "command": command,
                "error": result["isError"],
                "sha": gate.sha(body),
            }
            if not result["isError"]:
                notice = gate.issue(folder, arm, number, " ".join(command), body)
                if notice:
                    result["content"].append({"type": "text", "text": notice})
            packet["encoded"] = time.time_ns()
            gate.once(d / f"{number:02d}.json", packet)
            event["index"] = number
    except ValueError as e:
        result = response(str(e), True)
    event.update(
        encoded=time.time_ns(),
        error=result["isError"],
        parts=len(result["content"]),
        body=gate.sha(result["content"][0]["text"]),
    )
    with (folder / "registrations.jsonl").open("a", encoding="utf8") as f:
        print(json.dumps(event), file=f)
    return result
