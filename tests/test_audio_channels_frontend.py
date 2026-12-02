"""Exercise actual channel/voice handlers in the ordinary offline suite."""
from pathlib import Path
import os
import shutil
import subprocess


def test_audio_channel_controller_completes():
    node = shutil.which('node')
    assert node, 'Node.js 22+ required'
    result = subprocess.run([node, '--test-reporter=tap', str(Path(__file__).with_name('nonbrowser_audio_channels.cjs'))],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    for marker in ('# tests 19', '# pass 19', '# fail 0', '# cancelled 0'):
        assert result.stdout.splitlines().count(marker) == 1, result.stdout + result.stderr
