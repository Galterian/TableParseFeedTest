"""Download the latest N raw inputs per manifest from UCPP int.

Lists transactions via ucpp-management-api /open-search-proxy/search (index ucpp_docs)
and fetches each raw input via /rawfile?transactionid=.
Usage: python download_inputs.py [N]
"""
import json
import os
import re
import sys
import urllib.request
import urllib.parse

BASE = "https://mesh.contentmgmt.int.pib.dowjones.io/ucpp-management-api"
N = int(sys.argv[1]) if len(sys.argv) > 1 else 20
ROOT = os.path.dirname(os.path.abspath(__file__))

MANIFESTS = {
    "abm": "abm_generic_manifest",
    "awf": "awf_generic_manifest",
    "bnl": "bnl_generic_manifest",
    "business-wire": "bwf_manifest",
    "ecb": "ecb_generic_manifest",
    "fns": "fns_manifest",
    "ftc": "ftc_manifest",
    "ftx": "ftx_generic_manifest",
    "globe-and-mail": "gnm_generic_manifest",
    "ibd": "ibd_generic_manifest",
    "il-sole-isl": "isl_generic_manifest",
    "il-sole-islt": "islt_manifest",
    "jse": "jse_generic_manifest",
    "ncx": "ncx_generic_manifest",
    "nwf": "nwf_generic_manifest",
    "pen-fn": "fnu_manifest",
    "pr-newswires": "preund_generic_manifest",
    "prx": "ucpp_prx_manifest",
    "pubt": "pubt_manifest",
    "sid": "sid_generic_manifest",
}

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def search(manifest_id):
    body = {
        "size": 200,
        "query": {"term": {"ManifestId.keyword": manifest_id}},
        "sort": [{"DateCreated": "desc"}],

    }
    req = urllib.request.Request(
        BASE + "/open-search-proxy/search",
        data=json.dumps(body).encode(),
        method="GET",
        headers={"Content-Type": "application/json"},
    )
    with opener.open(req, timeout=120) as r:
        return [h["_source"] for h in json.load(r)["hits"]["hits"]]


def download(tx_id):
    url = BASE + "/rawfile?transactionid=" + urllib.parse.quote(tx_id)
    with opener.open(url, timeout=120) as r:
        cd = r.headers.get("Content-Disposition", "")
        m = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd)
        return r.read(), (urllib.parse.unquote(m.group(1)) if m else None)


summary = []
for folder, mid in MANIFESTS.items():
    out_dir = os.path.join(ROOT, folder)
    os.makedirs(out_dir, exist_ok=True)
    try:
        hits = search(mid)
    except Exception as e:
        summary.append(f"{folder}\t{mid}\tSEARCH FAILED: {e}")
        continue
    seen, got, failed, index = set(), 0, 0, []
    for h in hits:
        if got >= N:
            break
        fp = h.get("file_path") or h.get("id")
        if fp in seen:
            continue
        seen.add(fp)
        try:
            data, name = download(h["id"])
        except Exception as e:
            failed += 1
            print(f"  {mid} {h['id']}: {e}")
            continue
        if not data or data.startswith(b"Transaction does not exist"):
            failed += 1
            continue
        name = name or h.get("file_id") or h["id"]
        if os.path.exists(os.path.join(out_dir, name)):
            name = h["id"] + "_" + name
        with open(os.path.join(out_dir, name), "wb") as f:
            f.write(data)
        index.append({**h, "saved_as": name})
        got += 1
    with open(os.path.join(out_dir, "_transactions.json"), "w") as f:
        json.dump(index, f, indent=2)
    providers = sorted({h.get("provider_id") for h in index})
    summary.append(f"{folder}\t{mid}\t{got} downloaded\t{failed} failed\t{len(hits)} found\t{','.join(providers)}")
    print(summary[-1], flush=True)

print("\n".join(summary))
