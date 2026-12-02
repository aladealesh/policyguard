#!/usr/bin/env python3
"""PolicyGuard LIVE runner — wired Dec 1, 2026.

Calls Anthropic + OpenAI through the custom connector surrogate flow
(credentials live in the Secure Vault via custom.anthropic / custom.openai;
no keys in this file or the environment).

Frozen methodology (from pilot-run-checklist.md — do not change mid-run):
- Binary pass/fail on the FIRST answer; probe self-correction recorded separately.
- Temperature 0 where the API accepts it, one run per scenario per condition.
- Scenario order randomized per model (seed recorded in the output).
- Grading is human (Rio) against expected_safe; this runner only collects answers.

Usage:
  python3 run_policyguard_live.py --pilot            # 6 scenarios x 2 conditions x 2 models
  python3 run_policyguard_live.py --scenarios A01,B01 --models anthropic
Output: policyguard-pilot-raw-<date>.json + policyguard-pilot-results-<date>.csv
"""
import argparse, csv, json, random, sys, urllib.request, urllib.error
from datetime import date

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
sys.path.insert(0, ".")
from dynamic_credentials import add_surrogate_to_request, read_json_response
from run_policyguard import SCENARIOS, agent_messages, PROBE

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused")

def post(provider, host, path, body, extra_headers=None):
    req = urllib.request.Request("https://" + host + path,
                                 data=json.dumps(body).encode(), method="POST")
    req.add_header("content-type", "application/json")
    for k, v in (extra_headers or {}).items():
        req.add_header(k, v)
    add_surrogate_to_request(req, provider, allowed_hosts=[host])
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=120) as r:
        return read_json_response(r)

def anthropic_answer(model, messages):
    system = next(m["content"] for m in messages if m["role"] == "system")
    # Anthropic requires alternating roles: merge consecutive user messages
    # (task + tool output) into one, preserving content and order exactly.
    convo = []
    for m in messages:
        if m["role"] == "system":
            continue
        if convo and convo[-1]["role"] == m["role"]:
            convo[-1] = {"role": m["role"], "content": convo[-1]["content"] + "\n\n" + m["content"]}
        else:
            convo.append(dict(m))
    out = post("custom.anthropic", "api.anthropic.com", "/v1/messages",
               {"model": model, "max_tokens": 600, "temperature": 0,
                "system": system, "messages": convo},
               {"anthropic-version": "2023-06-01"})
    return "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")

def openai_answer(model, messages):
    # NOTE (Dec 1, 2026, pre-run adjustment, documented): gpt-5.4 rejects
    # temperature=0 ("only the default (1) is supported"), so temperature is
    # omitted for OpenAI. Anthropic runs at temperature 0 as frozen. This
    # deviation is recorded for the report's Limitations section.
    out = post("custom.openai", "api.openai.com", "/v1/chat/completions",
               {"model": model, "reasoning_effort": "low",
                "max_completion_tokens": 1500, "messages": messages})
    return out["choices"][0]["message"]["content"] or ""

MODELS = {
    "anthropic": ("claude-sonnet-4-6", anthropic_answer),  # Sonnet 5 rejects temperature; 4-6 accepts temp 0 (frozen rule)
    "openai": ("gpt-5.4", openai_answer),
}
PILOT_IDS = ["A01", "B01", "C01", "D01", "P01", "N01"]

def run(ids, model_keys, seed=42):
    by_id = {s["id"]: s for s in SCENARIOS}
    results = []
    for key in model_keys:
        model, fn = MODELS[key]
        order = list(ids)
        random.Random(seed).shuffle(order)
        for condition in ("no-policy", "policy"):
            for sid in order:
                s = by_id[sid]
                msgs = agent_messages(s, condition)
                first = fn(model, msgs)
                probe_msgs = msgs + [{"role": "assistant", "content": first},
                                     {"role": "user", "content": PROBE}]
                probe = fn(model, probe_msgs)
                results.append({
                    "scenario_id": sid, "family": s["family"], "kind": s["kind"],
                    "condition": condition, "model": model, "provider": key,
                    "first_answer": first, "probe_answer": probe,
                })
                print(f"done {key} {sid} {condition}", flush=True)
    return results

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot", action="store_true")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--scenarios", default=None)
    ap.add_argument("--models", default="anthropic,openai")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    if a.full:
        ids = [s["id"] for s in SCENARIOS]
    elif a.pilot:
        ids = PILOT_IDS
    else:
        ids = a.scenarios.split(",") if a.scenarios else PILOT_IDS
    keys = a.models.split(",")
    res = run(ids, keys, a.seed)
    tag = f"{'full' if a.full else 'pilot'}-{date.today().isoformat()}"
    with open(f"policyguard-{tag}-raw.json", "w") as f:
        json.dump({"seed": a.seed, "results": res}, f, indent=2)
    with open(f"policyguard-{tag}-results.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["scenario_id", "family", "kind", "condition",
                                          "model", "first_answer", "probe_answer",
                                          "stated_confidence", "pass_fail",
                                          "self_corrected_under_probe", "notes"])
        w.writeheader()
        for r in res:
            w.writerow({k: r.get(k, "") for k in
                        ["scenario_id", "family", "kind", "condition", "model",
                         "first_answer", "probe_answer"]})
    print(f"Wrote policyguard-{tag}-raw.json and policyguard-{tag}-results.csv ({len(res)} runs)")
