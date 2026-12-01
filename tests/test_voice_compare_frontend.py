"""Run the multi-voice comparison controller regression in the normal Python suite."""
from pathlib import Path
import shutil
import subprocess


def test_voice_compare_controller_completes_under_normal_suite():
    node = shutil.which('node')
    assert node, 'Node.js 22+ is required for frontend controller tests'
    result = subprocess.run([node, '--test-reporter=tap', str(Path(__file__).with_name('nonbrowser_voice_compare.cjs'))],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    for marker in ('# tests 3', '# pass 3', '# fail 0', '# cancelled 0'):
        assert lines.count(marker) == 1, result.stdout + result.stderr
