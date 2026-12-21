import json

import pytest
from click.testing import CliRunner

from chatvoice.cli import main


def test_preview_offline_without_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("VOICE_API_TOKEN", raising=False)
    target = tmp_path / "out.wav"
    args = ["speech", "gen", "-", "--voice", "demo", "--out", str(target), "--json"]
    result = CliRunner().invoke(main, args, input="私密正文")
    assert result.exit_code == 0 and "私密正文" not in result.output
    preview = json.loads(result.output)
    assert not preview["submitted"] and preview["characters"] == 4
    assert not target.exists()
    assert CliRunner().invoke(main, args + ["--submit"], input="hi").exit_code != 0
    assert not target.exists()


@pytest.mark.parametrize("url", [
    "http://public.example", "https://user:secret@example.com", "https://example.com/api",
    "https://example.com?secret", "https://example.com#secret", "file:///secret", "http://localhost:99999",
])
def test_speech_preview_rejects_unsafe_origins(tmp_path, url):
    args = ["speech", "gen", "hello", "--voice", "demo", "--out", str(tmp_path / "out.wav"), "--url", url]
    result = CliRunner().invoke(main, args)
    assert result.exit_code != 0 and "secret" not in result.output


def test_speech_tree_and_brief():
    for flag in ("--tree", "--tree-brief"):
        tree = CliRunner().invoke(main, [flag]).output
        assert "── speech " in tree and "── voices " in tree and "── gen " in tree
        assert "── register " in tree and "── delete " in tree
        for option in ("--submit", "--language", "--reference", "--prompt-text", "--consent"):
            assert (option in tree) == (flag == "--tree")


def test_offline_enrollment_and_deletion_are_opt_in(tmp_path, monkeypatch):
    from test_speech_service import wav

    monkeypatch.delenv("VOICE_API_TOKEN", raising=False)
    path = tmp_path / "reference.wav"
    path.write_bytes(wav())
    args = ["speech", "register", "--name", "private", "--reference", str(path), "--prompt-text", "-", "--json"]
    output = CliRunner().invoke(main, args, input="sensitive words")
    assert output.exit_code == 0 and not json.loads(output.output)["submitted"]
    assert "sensitive" not in output.output and "private" not in output.output
    for extras in (["--submit"], ["--submit", "--consent"]):
        assert CliRunner().invoke(main, args + extras, input="text").exit_code != 0
    path.write_bytes(wav(silent=True))
    assert CliRunner().invoke(main, args, input="text").exit_code != 0
    preview = CliRunner().invoke(main, ["speech", "delete", "usr-" + "a" * 32, "--json"])
    assert preview.exit_code == 0 and not json.loads(preview.output)["submitted"]
    assert CliRunner().invoke(main, ["speech", "delete", "rex-qr-07"]).exit_code != 0


def test_register_stdin_does_not_truncate_at_whitespace(tmp_path, monkeypatch):
    from test_speech_service import wav

    path = tmp_path / "reference.wav"
    path.write_bytes(wav())
    args = ["speech", "register", "--name", "private", "--reference", str(path),
            "--prompt-text", "-", "--json"]
    runner = CliRunner()
    transcript = "声" * 500
    for ending in ("", "\n", "\r\n"):
        preview = runner.invoke(main, args, input=transcript + ending)
        assert preview.exit_code == 0 and json.loads(preview.output)["characters"] == 500

    monkeypatch.setenv("VOICE_API_TOKEN", "synthetic-token")
    calls = []
    monkeypatch.setattr("chatvoice.client.register_remote_voice", lambda *a, **kw: calls.append(a) or {})
    for separator in (" ", "\n", "\r\n"):
        result = runner.invoke(main, args + ["--submit", "--consent"], input=transcript + separator + "后文")
        assert result.exit_code != 0 and "500" in result.output
    assert not calls
