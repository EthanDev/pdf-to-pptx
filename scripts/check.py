"""Run real offline checks using the project venv when available."""
from pathlib import Path
import os
import subprocess
import sys

root=Path(__file__).resolve().parents[1]
python=root/'.venv/bin/python'
if not python.exists():python=Path(sys.executable)
for test in ('tests/test_all.py','tests/test_hardening.py','tests/test_mcp_client.py','tests/test_cloud_state.py','tests/test_cloud_http.py','tests/test_cloud_deploy.py','tests/test_live_proofs.py','tests/test_drive_fetch.py'):
    subprocess.run([str(python),'-W','ignore',test],cwd=root,check=True)

layout={**os.environ,'PYTHONPATH':'app'}
for test in ('tests/test_fonts.py','tests/test_line_layout.py','tests/test_underline.py','tests/test_report_safety.py','tests/test_worker_policy.py'):
    subprocess.run([str(python),'-W','ignore',test],cwd=root,check=True,env=layout)
# pytest is not in requirements.lock, so this suite cannot run in CI yet.
if subprocess.run([str(python),'-c','import pytest'],capture_output=True).returncode == 0:
    subprocess.run([str(python),'-m','pytest','-q','tests/test_font_policy_api.py'],cwd=root,check=True,env=layout)
else:
    print('NOT RUN: tests/test_font_policy_api.py (pytest is not installed)')

if sys.platform == 'linux':
    subprocess.run([str(python),'-W','ignore','tests/test_worker_linux.py'],cwd=root,check=True)
