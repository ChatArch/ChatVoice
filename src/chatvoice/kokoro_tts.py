"""Optional local Kokoro synthesis in a short-lived, CPU-only interpreter."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

CHANNEL = "tts-kokoro"
MODEL = "Kokoro-82M-v1.1-zh / ONNX"
VOICES = ("zf_001", "zf_018", "zf_032", "zm_010", "zm_020", "zm_033")
MAX_CHARS = 80
TIMEOUT = 50
_SLOT = threading.BoundedSemaphore(1)


def _models(python: Path) -> Path:
    # Keep the interpreter's venv path. Resolving its symlink would lose the model root.
    return python.parent.parent.parent / "models" / "kokoro-1.1-zh"


def configured(python: str) -> bool:
    executable = Path(python)
    if not executable.is_absolute() or not executable.is_file() or not os.access(executable, os.X_OK):
        return False
    return all((_models(executable) / name).is_file()
               for name in ("config.json", "kokoro-v1.1-zh.onnx", "voices-v1.1-zh.bin"))


class KokoroError(Exception):
    """Safe public error. Never expose the subprocess's stderr or input."""

    def __init__(self, status: int, message: str, reason: str = "request"):
        super().__init__(message)
        self.status = status
        self.reason = reason


def synthesize(python: str, text: str, voice: str, fmt: str) -> bytes:
    from chatvoice.tts_api import _valid_audio

    if not configured(python):
        raise KokoroError(503, "本地 Kokoro 运行环境或模型不完整。", "configuration")
    if voice not in VOICES or fmt not in ("mp3", "wav"):
        raise KokoroError(400, "请选择 Kokoro 支持的音色和格式。")
    if not text.strip() or len(text) > MAX_CHARS:
        raise KokoroError(400, f"Kokoro 每次支持 1–{MAX_CHARS} 字，请分段生成。")
    if not _SLOT.acquire(blocking=False):
        raise KokoroError(429, "本地 Kokoro 正在生成其他语音，请稍后重试。")
    try:
        # Use an isolated process with no provider credentials. The text and audio
        # travel over pipes only. TimeoutExpired kills and waits for this child.
        result = subprocess.run(
            [python, "-I", "-B", str(Path(__file__).resolve())],
            input=json.dumps([text, voice, fmt]).encode("ascii"),
            env={"OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
                 "CUDA_VISIBLE_DEVICES": "-1", "TMPDIR": str(_models(Path(python)).parent.parent)},
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=TIMEOUT,
        )
        if result.returncode or not _valid_audio(result.stdout, fmt):
            raise KokoroError(502, "本地 Kokoro 未生成有效音频，请检查模型或缩短文字。", "protocol")
        return result.stdout
    except subprocess.TimeoutExpired:
        raise KokoroError(504, "本地 Kokoro 生成超时，请缩短文字。", "timeout") from None
    except OSError:
        raise KokoroError(503, "无法启动本地 Kokoro，请检查运行环境。", "configuration") from None
    finally:
        _SLOT.release()


def _render(text: str, voice: str, fmt: str) -> bytes:
    import onnxruntime as ort
    import soundfile as sf
    from kokoro_onnx import Kokoro
    from misaki import zh

    models = _models(Path(sys.executable))
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(models / "kokoro-v1.1-zh.onnx"), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    engine = Kokoro.from_session(session, str(models / "voices-v1.1-zh.bin"),
                                 vocab_config=str(models / "config.json"))
    convert = zh.ZHG2P(version="1.1", en_callable=engine.tokenizer.phonemize)
    phonemes, _ = convert(text)
    samples, rate = engine.create(phonemes, voice=voice, speed=1.0, is_phonemes=True)
    if not 0 < len(samples) <= rate * 90:
        raise ValueError("Invalid audio duration")
    audio = io.BytesIO()
    sf.write(audio, samples, rate, format=fmt.upper(), subtype="PCM_16" if fmt == "wav" else "MPEG_LAYER_III")
    return audio.getvalue()


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        data = _render(*json.load(sys.stdin.buffer))
    sys.stdout.buffer.write(data)
