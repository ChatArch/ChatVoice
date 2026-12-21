"""Exercise the private voice library without a browser or live service."""
from pathlib import Path
import subprocess


def test_personal_voice_controllers():
    script = Path(__file__).with_name("nonbrowser_personal_voices.cjs")
    result = subprocess.run(
        ["node", "--test-reporter=tap", str(script)],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "# pass 10" in result.stdout.splitlines(), result.stdout
