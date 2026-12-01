#!/usr/bin/env python3
"""Run every input under Inputs/<provider>/ through the feed pipeline twice, once with the native
libTableParser.so and once with the managed C# port, and compare what came out.

  TableParseFeedTest -> ucpp-enricher -> ucpp-tableparse -> ucpp-parser-table-parse (native | managed)

Per input the provider's int manifest and story definitions come from a ucpp-management checkout
(configs/int/us), and the transaction metadata (provider id, manifest id, UCPP id) from
Inputs/<provider>/_transactions.json. The UCPP id is passed as --transaction-id so both runs
produce the same story ids. There are no regression fixtures for these inputs, so the fixture
comparison of run.sh is skipped (--no-compare): the two engines are compared with each other.

Compared, per input:
  tableparse   every tableparse call's response (tableparse/NN.<text|ada|x2e|error>.txt)
  enriched     enriched-data.json (what the enricher built from the tableparse output)
  story        every story the story rules produce (stories/NN.txt), wall-clock F/UEMTIME masked
  outcome      pipeline error (first line of error.txt), number of tableparse calls and stories

Usage: regress-engines.py [--management DIR] [--providers a,b] [--limit N] [--jobs N] [--out DIR]
Writes <out>/results.json and <out>/summary.txt.
"""
import argparse
import concurrent.futures as cf
import filecmp
import glob
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DLL = os.path.join(HERE, "bin", "Release", "net8.0", "TableParseFeedTest.dll")
COMPARED_TABLEPARSE = re.compile(r"^\d\d\.(text|ada|x2e|error)\.txt$")
# Wall-clock values the story rules write (abm: F/UEMTIME, the epoch time the story was built); masked
# before stories are compared.
STORY_CLOCK = re.compile(rb"(UEMTIME(?:=|&quot;|\")*)[0-9.]+")


def _strip_json_comments(text):
    """Drop // and /* */ comments outside strings, and trailing commas (ucpp-management configs use both;
    Newtonsoft accepts them)."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def load_json(path):
    with open(path, encoding="utf-8-sig") as f:
        text = f.read()
    # strict=False: raw control characters inside strings, which Newtonsoft also accepts
    try:
        return json.loads(text, strict=False)
    except ValueError:
        return json.loads(_strip_json_comments(text), strict=False)


def index_management(root):
    """manifest id -> files, (provider id) -> provider symbol, provider symbol -> story files."""
    base = os.path.join(root, "configs", "int", "us")
    manifests = {}
    for path in glob.glob(os.path.join(base, "manifests", "**", "*.json"), recursive=True):
        try:
            m = load_json(path)
        except Exception:
            continue
        if isinstance(m, dict) and "id" in m and "routes" in m:
            has_normalizer = any(isinstance(r, dict) and str(r.get("type", "")).lower() == "normalizer" for r in m["routes"] or [])
            manifests.setdefault(m["id"], []).append((m.get("version", ""), path, has_normalizer))
    symbols = {}
    for path in glob.glob(os.path.join(base, "providers", "**", "*.json"), recursive=True):
        try:
            p = load_json(path)
        except Exception:
            continue
        sym = p.get("providerSymbol")
        for method, feeds in (p.get("deliveryConfiguration") or {}).items():
            for feed in feeds if isinstance(feeds, list) else []:
                if isinstance(feed, dict) and feed.get("id"):
                    symbols[f"{feed['id']}_{method}"] = (sym, feed.get("manifestId"), str(feed.get("manifestVersion", "")))
    stories = {}
    for path in glob.glob(os.path.join(base, "stories", "**", "*.json"), recursive=True):
        try:
            s = load_json(path)
        except Exception:
            continue
        if isinstance(s, dict) and s.get("rules") is not None and s.get("providerSymbol"):
            stories.setdefault(s["providerSymbol"], []).append(path)
    return manifests, symbols, stories


def pick_manifest(manifests, manifest_id, wanted_version, symbol):
    candidates = [c for c in manifests.get(manifest_id) or [] if c[2]]
    if not candidates and symbol:
        # e.g. pubt: the transaction names executor_generic_manifest (no Normalizer route); the
        # provider's own manifest is the one that normalizes and calls tableparse.
        candidates = [c for mid, cs in manifests.items() if mid.startswith(symbol + "_") and "noop" not in mid for c in cs if c[2]]
        wanted_version = ""
    for version, path, _ in candidates:
        if wanted_version and str(version) == wanted_version:
            return path
    # newest version otherwise
    def key(c):
        return [int(x) if x.isdigit() else 0 for x in re.split(r"[.]", str(c[0]))]
    return sorted(candidates, key=key)[-1][1] if candidates else None


def merged_story(cfg_dir, symbol, story_files):
    """All story definitions of the provider symbol, as one rules list (the story producer evaluates each)."""
    rules = []
    for path in sorted(story_files):
        rules.extend(load_json(path)["rules"])
    out = os.path.join(cfg_dir, f"{symbol}_stories.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"id": f"{symbol}_merged", "rules": rules, "sources": sorted(story_files)}, f, indent=1)
    return out


def run_engine(engine, job):
    out = os.path.join(job["out"], engine)
    os.makedirs(out, exist_ok=True)
    args = ["dotnet", DLL, "--engine", engine, "--input", job["input"], "--no-compare",
            "--manifest", job["manifest"], "--story", job["story"], "--provider-symbol", job["symbol"],
            "--provider-id", job["provider_id"], "--transaction-id", job["transaction_id"], "--out", out]
    started = time.time()
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=job["timeout"], cwd=HERE)
        code, stdout = p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired as e:
        code, stdout = "timeout", (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
    with open(os.path.join(out, "run.log"), "w", encoding="utf-8") as f:
        f.write(stdout)
    m_calls = re.search(r"(\d+) tableparse calls, (\d+) failed", stdout)
    m_stories = re.search(r"^\s+(\d+) stories", stdout, re.M)
    failed = re.search(r"^PIPELINE FAILED: (.*)$", stdout, re.M)
    return {
        "exit": code,
        "seconds": round(time.time() - started, 1),
        "tableparse_calls": int(m_calls.group(1)) if m_calls else None,
        "tableparse_failed": int(m_calls.group(2)) if m_calls else None,
        "stories": int(m_stories.group(1)) if m_stories else None,
        "pipeline_error": failed.group(1).strip() if failed else None,
    }


def read(path):
    with open(path, "rb") as f:
        return f.read()


def compare(job):
    n, m = os.path.join(job["out"], "native"), os.path.join(job["out"], "managed")
    diffs = []
    tp_n = sorted(f for f in os.listdir(os.path.join(n, "tableparse")) if COMPARED_TABLEPARSE.match(f)) if os.path.isdir(os.path.join(n, "tableparse")) else []
    tp_m = sorted(f for f in os.listdir(os.path.join(m, "tableparse")) if COMPARED_TABLEPARSE.match(f)) if os.path.isdir(os.path.join(m, "tableparse")) else []
    if tp_n != tp_m:
        diffs.append({"what": "tableparse", "detail": f"responses native={tp_n} managed={tp_m}"})
    for f in sorted(set(tp_n) & set(tp_m)):
        a, b = read(os.path.join(n, "tableparse", f)), read(os.path.join(m, "tableparse", f))
        if f.endswith(".error.txt"):
            a, b = a.splitlines()[:1], b.splitlines()[:1]
        if a != b:
            diffs.append({"what": "tableparse", "detail": f})
    st_n = sorted(os.listdir(os.path.join(n, "stories"))) if os.path.isdir(os.path.join(n, "stories")) else []
    st_m = sorted(os.listdir(os.path.join(m, "stories"))) if os.path.isdir(os.path.join(m, "stories")) else []
    for f in sorted(set(st_n) | set(st_m)):
        if f not in st_n or f not in st_m:
            diffs.append({"what": "story", "detail": f"stories/{f} only from {'native' if f in st_n else 'managed'}"})
        elif STORY_CLOCK.sub(rb"\1#", read(os.path.join(n, "stories", f))) != STORY_CLOCK.sub(rb"\1#", read(os.path.join(m, "stories", f))):
            diffs.append({"what": "story", "detail": f"stories/{f}"})
    for f, what in (("enriched-data.json", "enriched"),):
        pa, pb = os.path.join(n, f), os.path.join(m, f)
        if os.path.exists(pa) != os.path.exists(pb):
            diffs.append({"what": what, "detail": f"{f} only from {'native' if os.path.exists(pa) else 'managed'}"})
        elif os.path.exists(pa) and not filecmp.cmp(pa, pb, shallow=False):
            diffs.append({"what": what, "detail": f})
    return diffs


def process(job):
    native = run_engine("native", job)
    managed = run_engine("managed", job)
    diffs = compare(job)
    for key in ("tableparse_calls", "stories", "pipeline_error"):
        if native[key] != managed[key]:
            diffs.append({"what": "outcome", "detail": f"{key}: native={native[key]} managed={managed[key]}"})
    if native["tableparse_calls"] is None and managed["tableparse_calls"] is None:
        status = "not reached"          # failed before the enricher's tableparse calls, on both engines
    elif diffs:
        status = "differ"
    else:
        status = "identical"
    return {**{k: job[k] for k in ("provider", "file", "symbol", "provider_id", "manifest_id", "transaction_id")},
            "status": status, "native": native, "managed": managed, "diffs": diffs}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--management", default=os.path.join(HERE, "..", "ucpp-management"))
    ap.add_argument("--inputs", default=os.path.join(HERE, "Inputs"))
    ap.add_argument("--providers", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=240)
    ap.add_argument("--out", default=os.path.join(HERE, "out", "regress-engines"))
    ap.add_argument("--no-build", action="store_true")
    a = ap.parse_args()

    if not a.no_build:
        subprocess.run(["dotnet", "build", os.path.join(HERE, "TableParseFeedTest.csproj"), "-c", "Release",
                        "-nologo", "-v", "quiet", "-clp:ErrorsOnly"], check=True)

    manifests, symbols, stories = index_management(a.management)
    cfg_dir = os.path.join(a.out, "_config")
    os.makedirs(cfg_dir, exist_ok=True)

    jobs, skipped = [], []
    wanted = set(filter(None, a.providers.split(",")))
    for prov_dir in sorted(glob.glob(os.path.join(a.inputs, "*", ""))):
        provider = os.path.basename(os.path.dirname(prov_dir))
        if wanted and provider not in wanted:
            continue
        tx_path = os.path.join(prov_dir, "_transactions.json")
        txs = {t.get("saved_as"): t for t in load_json(tx_path)} if os.path.exists(tx_path) else {}
        files = sorted(f for f in os.listdir(prov_dir)
                       if not f.startswith("_") and "Zone.Identifier" not in f and os.path.isfile(os.path.join(prov_dir, f)))
        if a.limit:
            files = files[:a.limit]
        for name in files:
            tx = txs.get(name)
            if not tx:
                skipped.append({"provider": provider, "file": name, "reason": "no entry in _transactions.json"})
                continue
            sym, manifest_id, manifest_version = symbols.get(tx["provider_id"], (None, tx.get("manifest_id"), ""))
            manifest = pick_manifest(manifests, tx.get("manifest_id") or manifest_id, manifest_version, sym)
            if not sym or not manifest or sym not in stories:
                skipped.append({"provider": provider, "file": name,
                                "reason": f"no {'provider symbol' if not sym else 'manifest' if not manifest else 'story'} for {tx['provider_id']}/{tx.get('manifest_id')}"})
                continue
            jobs.append({"provider": provider, "file": name, "input": os.path.join(prov_dir, name),
                         "symbol": sym, "provider_id": tx["provider_id"], "manifest_id": tx.get("manifest_id"),
                         "transaction_id": tx["id"], "manifest": manifest,
                         "story": merged_story(cfg_dir, sym, stories[sym]),
                         "out": os.path.join(a.out, provider, re.sub(r"[^\w.-]", "_", name)),
                         "timeout": a.timeout})

    print(f"{len(jobs)} input(s), {len(skipped)} skipped, {a.jobs} in parallel", flush=True)
    results = []
    with cf.ThreadPoolExecutor(max_workers=a.jobs) as pool:
        for i, r in enumerate(pool.map(process, jobs), 1):
            results.append(r)
            print(f"[{i}/{len(jobs)}] {r['status']:<11} {r['provider']}/{r['file']}"
                  + (f"  ({'; '.join(d['what'] + ': ' + d['detail'] for d in r['diffs'][:2])})" if r["diffs"] else ""), flush=True)

    with open(os.path.join(a.out, "results.json"), "w", encoding="utf-8") as f:
        json.dump({"results": results, "skipped": skipped,
                   "management_head": subprocess.run(["git", "-C", a.management, "log", "-1", "--format=%h %cd", "--date=short"],
                                                     capture_output=True, text=True).stdout.strip()}, f, indent=1)
    by = {}
    for r in results:
        by.setdefault(r["provider"], {}).setdefault(r["status"], 0)
        by[r["provider"]][r["status"]] += 1
    lines = [f"{p:<16} " + "  ".join(f"{k}={v}" for k, v in sorted(c.items())) for p, c in sorted(by.items())]
    total = {s: sum(1 for r in results if r["status"] == s) for s in ("identical", "differ", "not reached")}
    lines.append(f"TOTAL            identical={total['identical']}  differ={total['differ']}  not reached={total['not reached']}  skipped={len(skipped)}")
    with open(os.path.join(a.out, "summary.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 1 if total["differ"] else 0


if __name__ == "__main__":
    sys.exit(main())
