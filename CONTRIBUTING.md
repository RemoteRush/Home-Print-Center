# Contributing

Fork this project and open a pull request against main. Include the reason, how to reproduce, tests run, and any remaining gaps. Use synthetic examples. Do not share documents, personal hostnames, Tailscale addresses or credentials. See [Security](SECURITY.md) for private reports.

Use Python 3.12, Node for syntax checks and a fresh virtual environment. From the project root on Linux run

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r tests/requirements.txt
.venv/bin/python -IB -m unittest discover -s tests
node --check app/static/app.js
```

Optional browser checks use mocked network responses.

```bash
.venv/bin/python -m pip install playwright==1.66.1
.venv/bin/python -m playwright install chromium
.venv/bin/python -IB tests/browser_smoke.py
```

The browser test uses a reserved .invalid domain with all requests intercepted. Set HPC_SCREENSHOT=1 only when updating the demo image. Run print-only and scanner image checks in CI. Avoid adding runtime dependencies to print-only mode. Keep setup fail-closed, keep all submissions through CUPS and never retry an uncertain print automatically.

Contributions are offered under the project MIT license. Document third-party code and its license before inclusion.
