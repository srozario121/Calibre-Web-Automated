# Research-paper library on the EVO-X3 (stock CWA + side analysis script)

This is the **low-upkeep** route: run **unmodified** Calibre-Web-Automated (CWA)
from Docker, and add research-paper *analysis* with a small host-side script that
writes into a Calibre custom column. Nothing in the CWA image is patched, so
upstream updates are just a `docker compose pull`.

```
PDF dropped in ./ingest  ->  CWA imports it (kept as PDF)  ->  book in library
                                                                    |
                        paper-analyzer.py scans for empty #analysis |
                        pdftotext -> local LLM -> calibredb set #analysis
                                                                    |
                   CWA shows the analysis + serves it over OPDS / KOReader sync
                                                                    v
                                                          reaches the Kindle
```

## Target
GMKtec EVO-X3, Ubuntu, amd64 — a standard Docker host. The CWA image is amd64,
so no special steps. The analysis uses the EVO-X3's own local LLM, so paper text
never leaves the machine.

## 1. Install prerequisites
```bash
sudo apt update
sudo apt install -y docker.io docker-compose-v2 calibre poppler-utils python3
sudo usermod -aG docker "$USER"   # then log out/in
```
`calibre` provides `calibredb`; `poppler-utils` provides `pdftotext`.

## 2. Deploy CWA
```bash
mkdir -p ~/cwa && cd ~/cwa
cp /path/to/this/repo/deploy/docker-compose.yml .
mkdir -p config ingest originals library
# set PUID/PGID in docker-compose.yml to your own:
id -u ; id -g
docker compose up -d
```
Open `http://<evo-x3-ip>:8083`, log in with **admin / admin123**, and
**change the admin password immediately** (Admin → Edit User).

On first run CWA will ask for the library path — point it at `/calibre-library`.

## 3. Keep PDFs as PDFs
By default CWA converts PDFs to EPUB on import. To store papers untouched:
**Settings → Admin → Edit Basic Configuration → Ingest** and add `pdf` to the
*auto-convert ignored formats* list (and/or enable keeping original formats).
Originals are also preserved under `./originals` regardless.

## 4. Create the analysis column
Run once, against the library created above:
```bash
calibredb add_custom_column --library-path ~/cwa/library analysis "Analysis" comments
```
`comments` = a long-text field. It then shows on each book's page in CWA.

## 5. Install the analyzer
```bash
sudo mkdir -p /opt/paper-analyzer
sudo cp /path/to/this/repo/deploy/paper-analyzer/analyze.py /opt/paper-analyzer/
sudo cp /path/to/this/repo/deploy/paper-analyzer/paper-analyzer.env.example /etc/paper-analyzer.env
sudoedit /etc/paper-analyzer.env     # set CALIBRE_LIBRARY, LLM_BASE_URL, LLM_MODEL
```
Point `LLM_BASE_URL`/`LLM_MODEL` at whatever you already run on the EVO-X3
(Ollama: `http://localhost:11434/v1`; vLLM: `http://localhost:8000/v1`).

**Test on one paper first (no writes):**
```bash
DRY_RUN=1 POLL_SECONDS=0 \
CALIBRE_LIBRARY=~/cwa/library LLM_BASE_URL=... LLM_MODEL=... \
python3 /opt/paper-analyzer/analyze.py
```
When the output looks right, run it for real, then install the service:
```bash
sudo cp /path/to/this/repo/deploy/paper-analyzer/paper-analyzer.service \
        /etc/systemd/system/paper-analyzer@.service
sudo systemctl daemon-reload
sudo systemctl enable --now paper-analyzer@$USER
journalctl -u paper-analyzer@$USER -f
```

## 6. Read on the Kindle
In KOReader on the jailbroken Kindle, add CWA's OPDS catalogue
(`http://<evo-x3-ip>:8083/opds`) and/or set up KOReader progress sync against
CWA. Papers and their analysis then sync to the device.

## Notes
- The analyzer uses the official `calibredb` CLI (the same tool CWA drives
  internally), so it respects Calibre's own `metadata.db` locking. Running it on
  a 60 s poll alongside ingest is low-risk; if you ever see lock contention,
  widen `POLL_SECONDS`.
- `analyze.py` is a reviewed scaffold — check the prompt in it and confirm the
  `calibredb list --fields` custom-column name on your Calibre version before
  trusting it across the whole library.
- Everything here runs the **stock** image. If you later want the analysis
  generated inside the container and surfaced natively in CWA's UI, that's the
  "integrated fork" route and lives on its own branch.
