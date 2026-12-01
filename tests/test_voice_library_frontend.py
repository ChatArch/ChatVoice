"""Run the voice-library page controller regression in the normal Python suite."""
from pathlib import Path
import shutil
import subprocess


def test_voice_library_controller_completes_under_normal_suite():
    node = shutil.which('node')
    assert node, 'Node.js 22+ is required for frontend controller tests'
    result = subprocess.run([node, '--test-reporter=tap', str(Path(__file__).with_name('nonbrowser_voice_library.cjs'))],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    for marker in ('# tests 8', '# pass 8', '# fail 0', '# cancelled 0'):
        assert lines.count(marker) == 1, result.stdout + result.stderr
