"""Run the meeting home-screen controller regression in the normal Python suite."""
from pathlib import Path
import shutil
import subprocess


def test_meeting_home_controller_completes_under_normal_suite():
    node = shutil.which('node')
    assert node, 'Node.js 22+ is required for frontend controller tests'
    result = subprocess.run([node, '--test-reporter=tap', str(Path(__file__).with_name('nonbrowser_meeting_home.cjs'))],
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    for marker in ('# tests 4', '# pass 4', '# fail 0', '# cancelled 0'):
        assert lines.count(marker) == 1, result.stdout + result.stderr


def test_finish_and_delete_races():
    import subprocess
    from pathlib import Path
    result = subprocess.run(["node", "--test-reporter=tap", str(Path(__file__).with_name("nonbrowser_meeting_finish.cjs"))],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and "# pass 11" in result.stdout, result.stdout + result.stderr


def test_resume_meeting_controller():
    script = Path(__file__).with_name("nonbrowser_meeting_resume.cjs")
    result = subprocess.run(["node", "--test-reporter=tap", str(script)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and "# pass 8" in result.stdout.splitlines(), result.stdout + result.stderr
