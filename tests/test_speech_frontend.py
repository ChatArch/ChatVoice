from pathlib import Path
import shutil
import subprocess

import pytest


def test_speech_token_scope_selection_and_one_time_output():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for the frontend controller test")
    script = Path(__file__).with_name("nonbrowser_speech_tokens.cjs")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
