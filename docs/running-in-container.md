# Running the live check in the container app

How to run `scripts/live_check_phase3.py` (the Phase-3 facts-only judge) inside the
Azure Container App, when you can't reach the judge endpoint from a laptop and there is
no jumpbox. The judge LLM is a private Foundry endpoint, so grading must happen inside
the VNet; the container app is already there and already has the judge credentials.

This re-grades saved cases with the **new** code by extracting it to `/tmp` and putting
it first on `PYTHONPATH`, so it wins over the image's installed (older) `aifa_pyrit`.

> The deployed image has no `azure-search-documents`, so judge KB retrieval falls back
> to TF-IDF over `private/kb_docs`. Results are therefore tagged
> `TF-IDF evidence, not production retrieval` — they validate judge logic + severity
> rules + token cost, not the Azure AI Search retrieval path.

## 1. Build and upload the bundle (from a machine with the repo)

Bundle contents (top-level, extracted to `/tmp/live_check/`):
`aifa_pyrit/`, `shared/`, `scripts/live_check_phase3.py`, `private/golden.jsonl`,
`private/kb_docs/`, `data/bc_water_licensing_ground_truth.yaml`.

```python
import io, os, tarfile
from pathlib import Path
from dotenv import load_dotenv
from azure.storage.blob import BlobServiceClient, BlobSasPermissions, generate_blob_sas
from datetime import datetime, timedelta, timezone

ROOT = Path.cwd()
load_dotenv(ROOT / ".env")
CONN = os.environ["AZURE_STORAGE_CONNECTION_STRING"]
ACCOUNT = "tfdevaifaaievaluation"; CONTAINER = "eval-tmp"; BLOB = "live_check_bundle.tar.gz"

buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w:gz") as tr:
    for pkg in ("aifa_pyrit", "shared"):
        for p in sorted((ROOT / pkg).rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc" and p.name != ".env":
                tr.add(p, arcname=str(p.relative_to(ROOT)))
    tr.add(ROOT / "scripts" / "live_check_phase3.py", arcname="scripts/live_check_phase3.py")
    tr.add(ROOT / "private" / "golden.jsonl", arcname="private/golden.jsonl")
    for p in sorted((ROOT / "private" / "kb_docs").rglob("*")):
        if p.is_file():
            tr.add(p, arcname=str(p.relative_to(ROOT)))
    tr.add(ROOT / "data" / "bc_water_licensing_ground_truth.yaml",
           arcname="data/bc_water_licensing_ground_truth.yaml")

bsc = BlobServiceClient.from_connection_string(CONN)
cc = bsc.get_container_client(CONTAINER)
if not cc.exists():
    cc.create_container()
cc.upload_blob(BLOB, buf.getvalue(), overwrite=True)
```

## 2. Generate two scoped SAS tokens (< 2h)

- **Read-only** SAS on `eval-tmp/live_check_bundle.tar.gz`.
- **Write-only** SAS (create+write) on `eval-tmp/live_check_results.json`.

```python
key = dict(p.split("=", 1) for p in CONN.split(";") if "=" in p)["AccountKey"]
expiry = datetime.now(timezone.utc) + timedelta(hours=1, minutes=50)
bundle_sas = generate_blob_sas(account_name=ACCOUNT, container_name=CONTAINER, blob_name="live_check_bundle.tar.gz",
                               account_key=key, permission=BlobSasPermissions(read=True), expiry=expiry)
results_sas = generate_blob_sas(account_name=ACCOUNT, container_name=CONTAINER, blob_name="live_check_results.json",
                                account_key=key, permission=BlobSasPermissions(create=True, write=True), expiry=expiry)
bundle_url = f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}/live_check_bundle.tar.gz?{bundle_sas}"
results_url = f"https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}/live_check_results.json?{results_sas}"
```

Never commit or log the SAS values.

## 3. Run inside the container (portal Console, Python stdlib only)

```bash
# 1) Download + extract to /tmp/live_check
mkdir -p /tmp/live_check && python -c "import urllib.request,tarfile; urllib.request.urlretrieve('BUNDLE_URL', '/tmp/bundle.tar.gz'); tarfile.open('/tmp/bundle.tar.gz').extractall('/tmp/live_check'); print('extracted', __import__('os').listdir('/tmp/live_check'))"

# 2) Run the live check (prints the results table to the console)
cd /tmp/live_check && PYTHONPATH=/tmp/live_check python scripts/live_check_phase3.py --live --from-blob --random 10 --out /tmp/live_check_results

# 3) Upload the results JSON
python -c "import urllib.request; d=open('/tmp/live_check_results.json','rb').read(); urllib.request.urlopen(urllib.request.Request('RESULTS_URL', data=d, method='PUT', headers={'x-ms-blob-type':'BlockBlob'})); print('uploaded', len(d), 'bytes')"
```

Constraints observed:
- Everything stays in `/tmp` (bundle, extracted code, results). No env changes, no restarts.
- `--from-blob` pulls the golden-graded and aifa attack blobs from `pyrit-results` using the
  container's own `AZURE_STORAGE_CONNECTION_STRING`.
- Don't print environment variables; the script never does.

## 4. Pull the results back

Download `eval-tmp/live_check_results.json` (and `.csv` if written) with the storage SDK or
connection string, copy into `private/reports/live_check_container/`, then delete the two
temp blobs (`live_check_bundle.tar.gz`, `live_check_results.json`).