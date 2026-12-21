from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize('case', ['account','guest','guest-long','retained','failure','cancel','new','oversize','empty','open-error'])
def test_audio_import_controller(case):
    node = shutil.which('node')
    assert node
    result = subprocess.run([node, str(Path(__file__).with_name('nonbrowser_audio_import.cjs')), case], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines().count('PASS audio-import ' + case) == 1


def test_audio_import_ui_has_file_input_progress_cancel_and_default_privacy():
    source = (Path(__file__).resolve().parents[1] / 'src/chatvoice/web/static/index.html').read_text()
    for name in ['import-meeting-audio','meeting-import-file','meeting-import-status','cancel-meeting-import']:
        assert f'id="{name}"' in source
    assert "meeting-import-file').addEventListener('change'" in source
    assert "cancel-meeting-import').addEventListener('click'" in source
    assert '128 MiB' in source
def test_web_guide_describes_locked_meeting_routes_not_optional_import_retention():
    root = Path(__file__).resolve().parents[1]
    zh = (root / 'docs/web-guide.md').read_text()
    en = (root / 'docs/web-guide.en.md').read_text()
    assert '导入始终建立“录音+识别”会议' in zh
    assert '在原会议继续录音' in zh and '再次录音须新建会议' not in zh
    assert 'Import always creates a recording-and-transcription meeting' in en
    assert 'Continue recording in the same meeting' in en and 'A further recording requires a new meeting' not in en
    for stale in ['先选择是否保存原始录音', '结束后再次开始录音', 'Choose whether to retain the original', 'A later recording pass creates another audio asset']:
        assert stale not in zh + en
