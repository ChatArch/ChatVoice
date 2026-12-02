"""Exercise the actual recorder channel handlers in the normal offline suite."""
from pathlib import Path
import shutil
import subprocess


def test_recorder_channel_controller_completes_under_normal_suite():
    node = shutil.which('node')
    assert node, 'Node.js 22+ is required for frontend controller tests'
    version = subprocess.run([node, '--version'], capture_output=True, text=True, timeout=5, check=True)
    assert int(version.stdout.lstrip('v').split('.')[0]) >= 22
    result = subprocess.run(
        [node, '--test-reporter=tap', str(Path(__file__).with_name('nonbrowser_recorder_channels.cjs'))],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    for marker in ('# tests 8', '# pass 8', '# fail 0', '# cancelled 0'):
        assert lines.count(marker) == 1, result.stdout + result.stderr
