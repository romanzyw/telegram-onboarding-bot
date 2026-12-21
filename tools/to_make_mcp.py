"""Convert a generated blueprint into the flat module list that Make's MCP tools
(scenario_create / scenario_patch) accept: every module either `follows` another one or
starts an arm with `parent` (router route or error handler).

Usage:  python3 tools/to_make_mcp.py scenario-a-fixed.blueprint.json > out.json
"""
import json
import sys


def flatten(flow, out, parent=None):
    prev = None
    for m in flow:
        item = {"id": m["id"], "module": m["module"], "version": m.get("version", 1)}
        if prev is not None:
            item["follows"] = prev
        elif parent is not None:
            item["parent"] = parent
        else:
            item["root"] = "main"
        if m.get("filter"):
            item["filter"] = m["filter"]
        config = {}
        if m.get("parameters"):
            params = {k: v for k, v in m["parameters"].items() if v is not None}
            if params:
                config["parameters"] = params
        if m.get("mapper"):
            config["mapper"] = m["mapper"]
        item["config"] = config
        out.append(item)
        for idx, route in enumerate(m.get("routes") or []):
            flatten(route["flow"], out, {"moduleId": m["id"], "kind": "route", "index": idx})
        if m.get("onerror"):
            flatten(m["onerror"], out, {"moduleId": m["id"], "kind": "errorHandler"})
        prev = m["id"]
    return out


def convert(bp):
    return {"name": bp.get("name", ""), "modules": flatten(bp["flow"], []),
            "settings": bp.get("metadata", {}).get("scenario", {}),
            # Telegram "Watch updates" is an instant (webhook) trigger: Make needs
            # scheduling "immediately". A polling interval makes every run fail with
            # "Cannot initialize the scenario".
            "scheduling": {"type": "immediately"} if bp.get("metadata", {}).get("instant")
                          else {"type": "indefinitely", "interval": 900}}


if __name__ == "__main__":
    print(json.dumps(convert(json.load(open(sys.argv[1]))), ensure_ascii=False, indent=1))
