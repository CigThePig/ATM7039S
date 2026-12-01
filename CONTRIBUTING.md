# Contributing evidence

Identify the exact chip, board revision, firmware image hash and source revision. A label such as `owl`, `s500`, `atm7059a` or `rg35xx` is not an equivalence proof. Original RG35XX and H700 models must never share an unqualified compatibility claim.

Add sources to `evidence/sources.json` and reproducible file hashes to `evidence/files.json`. Add a finding with exact claim, scope, confidence, source path/line range or binary hash/offset, validation and limitations. Record contradictory evidence in `evidence/contradictions.json`. A source-text observation may be verified while its applicability to ATM7039S remains inferred.

Edit register definitions only in `registers/canonical/hardware.json` or improve the reproducible extraction in `tools/build_dataset.py`; run the generator afterward. Never edit generated CSV, Markdown or headers by hand. `candidate:` entries are related-chip leads and must not be treated as safe MMIO definitions. Preserve unknown width/access/reset/field semantics rather than fill them from naming conventions.

Hardware-derived findings need an observation record in `evidence/observations.json` (schema in `evidence/schemas/observations.schema.json`), produced with a known version of `device/capture.sh` or another documented procedure. They also need explicit permission, procedure, equipment, artifacts, firmware identity and observed result. No live MMIO writes, power changes, boot modifications or SD-card experiments are authorized by this repository. The owner's failing factory card and working GarlicOS card are excluded from experimentation.

## Publication of physical research evidence

The default is open, reproducible research. Targeted memory snapshots, register captures, captured device trees, diagnostic payload outputs, and original measurement archives may be published when approved by the project owner after proportionate review. Preserve the actual bytes and their hashes wherever practical; derived summaries do not replace the originals.

- Record the capture procedure, firmware/build identity, address ranges, sizes, SHA-256 hashes and any redactions or omissions. Distinguish physical observations from reconstructed or emulated data.
- Inspect for credentials, private identifiers, unrelated personal data, private keys and other secrets. Do not publish those, even if captured incidentally. Avoid unrestricted RAM/storage dumps.
- Identify any vendor-derived material and its known or uncertain license. Small targeted captures necessary to document hardware behavior may be included with owner approval; this does not grant a license to third-party content or establish that redistribution is lawful. Prefer links/extraction instructions for complete proprietary firmware, libraries, ROM dumps, copied manuals or unrelated executable content. Retain applicable notices and respect third-party rights.
- Publish research evidence as such, not as a redistributable stock firmware package. Keep original private copies of any redacted evidence, with the original and published hashes recorded separately.
- Report privacy, licensing or attribution concerns via the repository's issue/contact channels; review credible reports promptly and remove or revise affected material where appropriate. Removal from the current branch does not erase copies, forks or Git history; escalate history cleanup when necessary.

Publication approval is separate from authorization for physical experiments and does not relax the hardware safety rules.

Before submitting:

```sh
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
python tools/research.py validate
python tools/research.py generate --check
python tools/render_html.py
```

CI checks structural integrity and reproducibility; passing CI cannot establish a hardware fact.
