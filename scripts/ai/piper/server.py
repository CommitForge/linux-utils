"""Bounded local Piper speech API. No request text or generated speech is retained."""
import io
import json
import math
import os
from pathlib import Path
import subprocess
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 65536
MAX_TEXT = 16000
LOCK = threading.Lock()
VOICE = None
VOICE_NAME = os.environ.get("PIPER_VOICE", "en_US-ljspeech-high")

def request_values(data, compatible=False):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    allowed = {"input", "model", "voice", "speed", "response_format"} if compatible else {"text", "speed", "sentence_silence", "format"}
    if not set(data) <= allowed:
        raise ValueError("Unsupported request fields")
    text = data.get("input" if compatible else "text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError("Text must contain between 1 and 16000 characters")
    voice, model = data.get("voice", VOICE_NAME), data.get("model", "piper")
    if not isinstance(voice, str) or not isinstance(model, str) or voice not in {VOICE_NAME, "default"} or model not in {"piper", VOICE_NAME}:
        raise ValueError("Only the configured local voice/model is supported")
    speed = data.get("speed", 1.0)
    silence = data.get("sentence_silence", .25)
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or not .6 <= speed <= 1.6:
        raise ValueError("Speed must be between 0.6 and 1.6")
    if isinstance(silence, bool) or not isinstance(silence, (int, float)) or not math.isfinite(silence) or not 0 <= silence <= 2:
        raise ValueError("Sentence silence must be between 0 and 2 seconds")
    fmt = data.get("response_format" if compatible else "format", "mp3" if compatible else "wav")
    if not isinstance(fmt, str) or fmt not in {"wav", "mp3"}:
        raise ValueError("Format must be wav or mp3")
    return text, float(speed), float(silence), fmt

def synthesize(text, speed, silence, fmt):
    from piper_tts import SynthesisConfig
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        VOICE.synthesize_wav(text, wav, syn_config=SynthesisConfig(length_scale=1 / speed, sentence_silence=silence))
    audio = output.getvalue()
    if len(audio) > 48 * 1024 * 1024:
        raise ValueError("Audio exceeds the request limit; split the text")
    if fmt == "mp3":
        result = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-codec:a", "libmp3lame", "-b:a", "160k", "-f", "mp3", "pipe:1"], input=audio, capture_output=True, timeout=30, check=True)
        audio = result.stdout
    return audio

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(180)
    def log_message(self, *_):
        pass
    def reply(self, status, body, mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path != "/health":
            return self.reply(404, b'{"error":"Not found"}')
        self.reply(200, json.dumps({"status":"ready", "engine":"piper", "voice":VOICE_NAME, "device":"cpu", "formats":["wav","mp3"]}).encode())
    def do_POST(self):
        if self.path not in {"/synthesize", "/v1/audio/speech"}:
            return self.reply(404, b'{"error":"Not found"}')
        if self.headers.get("Origin") or self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            return self.reply(403, b'{"error":"Use a local application/json client"}')
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                raise ValueError("Invalid request size")
            values = request_values(json.loads(self.rfile.read(length)), self.path.startswith("/v1/"))
        except (ValueError, UnicodeError):
            return self.reply(400, b'{"error":"Invalid speech request"}')
        if not LOCK.acquire(blocking=False):
            return self.reply(429, b'{"error":"Speech engine busy; retry when idle"}')
        try:
            audio = synthesize(*values)
            self.reply(200, audio, "audio/mpeg" if values[-1] == "mp3" else "audio/wav")
        except Exception:
            self.reply(500, b'{"error":"Speech generation failed"}')
        finally:
            LOCK.release()

if __name__ == "__main__":
    import onnxruntime
    from piper_tts import PiperVoice, PiperConfig
    if not VOICE_NAME.replace("_", "").replace("-", "").isalnum():
        raise ValueError("Invalid configured voice name")
    model = Path("/voices") / (VOICE_NAME + ".onnx")
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = max(1, min(4, int(os.environ.get("PIPER_THREADS", "2"))))
    options.inter_op_num_threads = 1
    VOICE = PiperVoice(session=onnxruntime.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"]), config=PiperConfig.from_dict(json.loads(Path(str(model)+".json").read_text())), download_dir=Path("/tmp"))
    ThreadingHTTPServer.request_queue_size = 8
    ThreadingHTTPServer(("0.0.0.0", 10200), Handler).serve_forever()
