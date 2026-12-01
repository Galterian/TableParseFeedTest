#!/usr/bin/env python3
"""HTML report for a regress-engines.py run: native libTableParser.so vs the managed C# port.

Usage: regress-report.py [results dir] [output.html]
"""
import collections
import glob
import html
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RUN = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "out", "regress-engines")
OUT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(RUN, "report.html")


def sh(*args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=30).stdout.strip()
    except Exception:
        return ""


def reason(result):
    """Why the pipeline stopped before tableparse: the innermost 'caused by', else the PIPELINE FAILED line."""
    log = os.path.join(RUN, result["provider"], re.sub(r"[^\w.-]", "_", result["file"]), "native", "run.log")
    try:
        text = open(log, encoding="utf-8", errors="replace").read()
    except OSError:
        return "no log"
    causes = re.findall(r"^\s*caused by: (.*)$", text, re.M)
    line = (causes[-1] if causes else (result["native"].get("pipeline_error") or "")).strip()
    line = re.sub(r"'[^']{1,60}'", "'…'", line) if "XPath query" not in line else line
    line = re.sub(r"Encoded XPath query '([^']*)'", r"Encoded (HtmlAgilityPack) XPath query '\1'", line)
    return line[:160] or f"exit {result['native'].get('exit')}"


def esc(s):
    return html.escape(str(s))


data = json.load(open(os.path.join(RUN, "results.json"), encoding="utf-8"))
results, skipped = data["results"], data["skipped"]

providers = collections.OrderedDict()
for r in sorted(results, key=lambda r: r["provider"]):
    p = providers.setdefault(r["provider"], {"symbol": r["symbol"], "manifest": r["manifest_id"], "inputs": 0,
                                             "identical": 0, "differ": 0, "not reached": 0, "calls": 0, "stories": 0})
    p["inputs"] += 1
    p[r["status"]] += 1
    if r["status"] != "not reached":
        p["calls"] += r["native"].get("tableparse_calls") or 0
        p["stories"] += r["native"].get("stories") or 0

total = {k: sum(p[k] for p in providers.values()) for k in ("inputs", "identical", "differ", "not reached", "calls", "stories")}
reached = total["identical"] + total["differ"]
diffs = [r for r in results if r["status"] == "differ"]
failed_tp = sum((r["native"].get("tableparse_failed") or 0) for r in results if r["status"] != "not reached")

reasons = collections.Counter()
reasons_by_provider = collections.defaultdict(collections.Counter)
for r in results:
    if r["status"] == "not reached":
        why = reason(r)
        reasons[why] += 1
        reasons_by_provider[why][r["provider"]] += 1

lib = os.path.realpath("/usr/local/lib/libTableParser.so")
lib_md5 = sh("md5sum", lib).split(" ")[0]
managed_head = sh("git", "-C", os.path.join(HERE, "..", "ucpp-parser-table-parse"), "log", "-1", "--format=%h %s")[:90]
tool_head = sh("git", "-C", HERE, "log", "-1", "--format=%h %s")[:90]


def st(kind, label):
    return f'<span class="st {kind}">{esc(label)}</span>'


rows = []
for name, p in providers.items():
    if p["differ"]:
        badge = st("crash", f"{p['differ']} differ")
    elif p["identical"]:
        badge = st("ok", "identical")
    else:
        badge = st("info", "not reached")
    rows.append(f"<tr><td>{esc(name)}</td><td><code>{esc(p['symbol'])}</code></td><td><code>{esc(p['manifest'])}</code></td>"
                f"<td class=num>{p['inputs']}</td><td class=num>{p['identical']}</td><td class=num>{p['differ']}</td>"
                f"<td class=num>{p['not reached']}</td><td class=num>{p['calls'] or '–'}</td><td>{badge}</td></tr>")

diff_rows = []
for r in diffs:
    details = "<br>".join(f"<b>{esc(d['what'])}</b>: <code>{esc(d['detail'])}</code>" for d in r["diffs"][:6])
    diff_rows.append(f"<tr><td>{esc(r['provider'])}</td><td><code>{esc(r['file'])}</code></td><td>{details}</td></tr>")

reason_rows = []
for why, n in reasons.most_common():
    provs = ", ".join(f"{esc(p)} ({c})" for p, c in sorted(reasons_by_provider[why].items()))
    reason_rows.append(f"<tr><td><code>{esc(why)}</code></td><td class=num>{n}</td><td>{provs}</td></tr>")

skip_rows = "".join(f"<tr><td>{esc(s['provider'])}</td><td><code>{esc(s['file'])}</code></td><td>{esc(s['reason'])}</td></tr>" for s in skipped)

verdict = (st("ok", "No differences") if not diffs and reached else
           st("crash", f"{len(diffs)} input(s) differ") if diffs else st("info", "Nothing reached tableparse"))

doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Feed regression: native vs managed libTableParser</title>
<style>
:root{{color-scheme:light;--s0:#f3f2ee;--s1:#fcfcfb;--s2:#f0efea;--b:#dddcd5;--t1:#0b0b0b;--t2:#52514e;--t3:#77766f;--acc:#2a78d6;
--good:#0ca30c;--goodt:#006300;--warn:#fab219;--serious:#ec835a;--crit:#d03b3b;--code:#efeee8}}
@media (prefers-color-scheme:dark){{:root{{color-scheme:dark;--s0:#121211;--s1:#1a1a19;--s2:#242422;--b:#3a3a37;--t1:#fff;--t2:#c3c2b7;--t3:#9a998f;--acc:#3987e5;--goodt:#5fd35f;--code:#2a2a27}}}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--s0);color:var(--t1);font:15px/1.5 "Segoe UI",system-ui,sans-serif}}
main{{max-width:1180px;margin:0 auto;padding:32px 24px 64px}}
header{{background:var(--s1);border:1px solid var(--b);border-top:4px solid var(--acc);border-radius:8px;padding:22px 26px;margin-bottom:20px}}
h1{{font-size:25px;margin:0 0 6px}}h2{{font-size:19px;margin:34px 0 10px;padding-bottom:6px;border-bottom:1px solid var(--b)}}
p{{margin:6px 0 10px}}.sub{{color:var(--t2)}}.muted{{color:var(--t3);font-size:13px}}
code{{font-family:Consolas,"Cascadia Mono",monospace;font-size:13px;background:var(--code);padding:1px 5px;border-radius:4px}}
pre{{background:var(--code);border-radius:6px;padding:10px 14px;overflow-x:auto;font:13px/1.45 Consolas,monospace}}
.tiles{{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:12px;margin:16px 0 4px}}
.tile{{background:var(--s1);border:1px solid var(--b);border-radius:8px;padding:14px 16px}}
.tile .k{{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--t2)}}
.tile .v{{font-size:30px;font-weight:650;line-height:1.15;margin:4px 0 2px;font-variant-numeric:tabular-nums}}
.tile .v small{{font-size:16px;font-weight:500;color:var(--t2)}}.tile .d{{font-size:13px;color:var(--t2)}}
.card{{background:var(--s1);border:1px solid var(--b);border-radius:8px;padding:14px 18px;margin:12px 0;overflow-x:auto}}
table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{text-align:left;padding:7px 10px;border-bottom:1px solid var(--b);vertical-align:top}}
th{{font-size:12px;text-transform:uppercase;letter-spacing:.03em;color:var(--t2);font-weight:600;background:var(--s2)}}
td.num,th.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
tr:last-child td{{border-bottom:none}}tr.total td{{font-weight:650;border-top:2px solid var(--b)}}
.st{{display:inline-flex;align-items:center;gap:6px;font-weight:600;font-size:13px;white-space:nowrap}}
.st::before{{display:inline-grid;place-items:center;width:18px;height:18px;border-radius:50%;font-size:11px;color:#fff;font-weight:700}}
.st.ok::before{{content:"\\2713";background:var(--good)}}.st.crash::before{{content:"\\00D7";background:var(--crit);font-size:14px}}
.st.info::before{{content:"i";background:var(--acc)}}.st.prop::before{{content:"!";background:var(--warn);color:#0b0b0b}}
ol li,ul li{{margin:4px 0}}
</style></head><body><main>
<header>
<h1>Feed regression: native vs managed libTableParser</h1>
<p class="sub">Each input in <code>TableParseFeedTest/Inputs</code> (latest int raw inputs per manifest) runs through the full chain twice:
<code>TableParseFeedTest → normalizer (ucpp-xmlprocessor / ucpp-jsonprocessor) → ucpp-enricher → ucpp-tableparse (HtmlParser) → ucpp-parser-table-parse → story producer</code>,
once with the native <code>libTableParser.so</code> and once with the managed C# engine (<code>--engine managed</code>). The two runs are compared with each other.</p>
<p class="muted">Native lib <code>{esc(lib)}</code> (md5 <code>{esc(lib_md5[:12])}</code>) · managed <code>{esc(managed_head)}</code> ·
tool <code>{esc(tool_head)}</code> · manifests/stories from ucpp-management <code>{esc(data.get('management_head',''))}</code> (configs/int/us)</p>
</header>

<div class="tiles">
<div class="tile"><div class="k">Inputs run</div><div class="v">{total['inputs']}</div><div class="d">{len(providers)} providers · {len(skipped)} skipped</div></div>
<div class="tile"><div class="k">Reached tableparse</div><div class="v">{reached}<small> / {total['inputs']}</small></div><div class="d">{sum(1 for p in providers.values() if p['identical'] or p['differ'])} providers</div></div>
<div class="tile"><div class="k">Native = managed</div><div class="v">{total['identical']}<small> / {reached}</small></div><div class="d">{verdict}</div></div>
<div class="tile"><div class="k">Tableparse calls compared</div><div class="v">{total['calls']}</div><div class="d">{failed_tp} returned an error on both engines</div></div>
<div class="tile"><div class="k">Stories produced</div><div class="v">{total['stories']}</div><div class="d">per engine, each compared</div></div>
<div class="tile"><div class="k">Not reached</div><div class="v">{total['not reached']}</div><div class="d">stopped before tableparse, on both engines</div></div>
</div>

<h2>1. Results per provider</h2>
<div class="card"><table>
<thead><tr><th>Provider</th><th>Symbol</th><th>Manifest</th><th class=num>Inputs</th><th class=num>Identical</th><th class=num>Differ</th><th class=num>Not reached</th><th class=num>Tableparse calls</th><th>Result</th></tr></thead>
<tbody>{''.join(rows)}
<tr class="total"><td>Total</td><td></td><td></td><td class=num>{total['inputs']}</td><td class=num>{total['identical']}</td><td class=num>{total['differ']}</td><td class=num>{total['not reached']}</td><td class=num>{total['calls']}</td><td></td></tr>
</tbody></table></div>
<p class="muted">Compared per input: every tableparse response (<code>tableparse/NN.text.txt</code>, or the first line of <code>NN.error.txt</code>), <code>enriched-data.json</code>,
every story the story rules produce (<code>stories/NN.txt</code>), the pipeline error, and the number of tableparse calls and stories.
<code>NN.request.txt</code> is not compared: it lists the native-only Reset fallback.</p>

<h2>2. Differences</h2>
{('<div class="card"><table><thead><tr><th>Provider</th><th>Input</th><th>What differs</th></tr></thead><tbody>' + ''.join(diff_rows) + '</tbody></table></div>')
 if diffs else '<div class="card">' + st("ok", "None") + ' Every input that reached tableparse produced byte-identical tableparse output, enriched data and story on both engines.</div>'}

<h2>3. Inputs that did not reach tableparse</h2>
<p>These stop before any tableparse call, identically on both engines, so they test nothing about libTableParser.</p>
<div class="card"><table><thead><tr><th>Where it stops</th><th class=num>Inputs</th><th>Providers</th></tr></thead><tbody>{''.join(reason_rows) or '<tr><td colspan=3>none</td></tr>'}</tbody></table></div>
{('<h3>Skipped</h3><div class="card"><table><thead><tr><th>Provider</th><th>Input</th><th>Reason</th></tr></thead><tbody>' + skip_rows + '</tbody></table></div>') if skipped else ''}

<h2>4. What runs for real, and what is stood in for</h2>
<div class="card">
<p>{st("ok", "Real code")} In-process, as project references: ucpp-xmlprocessor (<code>XmlProcessorV2</code>, legacy <code>HtmlProcessor</code> for
<code>UseHtmlParser</code>, <code>XslProcessor</code> with its <code>Xsl/Templates</code>), ucpp-jsonprocessor (<code>JsonHelper.ExtractData</code>),
the ucpp-jsonlogic-net normalizer / enricher / story operators, ucpp-enricher <code>Processor</code>, ucpp-tableparse <code>HtmlParser</code>,
the wrapper and the engine under test. ABM coding (<code>AbmEnricher</code>) and ADA generation (<code>CapiToHtmlConverter</code>, <code>HtmlValidatorService</code>) are the library's own classes.</p>
<p>{st("prop", "Offline")} Only external stores and non-deterministic values are replaced (<code>Pipeline/Stubs.cs</code>):</p>
<ul>
<li><code>use-module</code>: module rules read from <code>ucpp-management/configs/int/us/modules</code> instead of Redis/DynamoDB (same data).</li>
<li><code>rake</code>, <code>rake-list</code>, ABM code filters: the <code>ucpp-codefilter</code> table is not in git, so it is empty and no codes are dropped. Affects codelines only.</li>
<li><code>lookup</code>, <code>lookup-exists</code>: <code>Fixtures/lookups.json</code>. <code>chaining-code</code>: fixed sequence. Codelines only.</li>
<li><code>rtns-channel-code</code>: random channel 1..N replaced by 1 (otherwise the routing line differs between any two runs).</li>
<li><code>interchange-story</code> headline prefix <code>UCPP - RTN Interchange Message -</code>, taken from the int regression outputs (the storyproducer appsettings are not in the workspace).</li>
<li>ADA validation alerts and Slack notifications: no-ops.</li>
<li>Story comparison masks <code>F/UEMTIME</code> (abm), the wall-clock time the story was built.</li>
</ul>
</div>

<h2>5. How to reproduce</h2>
<pre>cd TableParseFeedTest
python3 regress-engines.py --jobs 3          # native + managed per input → out/regress-engines/results.json
python3 regress-report.py                   # this report
# one input by hand:
./run.sh --engine native  --input Inputs/&lt;provider&gt;/&lt;file&gt; --no-compare --manifest &lt;manifest&gt; --story &lt;story&gt; ...
./run.sh --engine managed --input ...</pre>
<p class="muted">Per input and engine, all artifacts are under <code>out/regress-engines/&lt;provider&gt;/&lt;file&gt;/&lt;native|managed&gt;/</code> (run.log, tableparse/, enriched-data.json, stories/).</p>
</main></body></html>"""

os.makedirs(os.path.dirname(os.path.abspath(OUT)), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    f.write(doc)
print(OUT)
