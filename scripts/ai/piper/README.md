# Free local speech: Piper

CPU-only, reusable Docker service using Piper1.9.0 and an English female
`en_US-ljspeech-high` voice. No account, paid API, subscription, GPU devices,
Docker socket or host-home mount is required inside the service. Inference stays
local after the initial software/model download. The default voice model card
lists its training dataset as public domain. Piper itself is GPL3; retain its
license requirements when redistributing software/images. Review model cards
before selecting other voices; their terms can differ.

## Install and use

Run as your ordinary Docker-enabled user from this directory:

```sh
python3 manage-piper.py install
python3 manage-piper.py status
python3 manage-piper.py speak --text-file /path/to/narration.txt --output /path/to/narration.mp3
python3 manage-piper.py stop
python3 manage-piper.py start
```

Install builds the image, downloads a missing voice, saves private settings and
recreates just this stateless service. Finish active speech requests before installing.
Voice files and private settings remain intact. This explicit recreation also
supports legacy Compose1 with newer Docker engines. It does not restart Ollama,
Qwen, Cline or WebUI.
Existing output files are never overwritten by the speak command. Private voice
files and settings live under the user's XDG data directory, outside Git.
For another host loopback port, use `--port 10201 install`. Another voice can be
selected explicitly with `--voice IDENTIFIER install`, after checking its terms.
The current image tag is intentionally pinned; it is not an automatic updater.
Restarting Docker also restarts this service unless it was explicitly stopped.

## API

Default endpoint: `http://127.0.0.1:10200`. There is no public-host listener.
`GET /health` reports the selected voice and readiness.
`POST /synthesize` accepts JSON with `text`, optional `speed`0.6–1.6,
`sentence_silence`0–2, and `format` (`wav` default or `mp3`).
`POST /v1/audio/speech` is a small compatible interface accepting `input`,
`model` (`piper`), `voice` (`default` or the configured identifier), `speed`, and
`response_format` (`mp3` default or `wav`). It does not implement cloud provider
voice catalogs, instructions or streaming. Model/voice paths never come from
requests. Browser-origin requests are refused; call through a local backend or
CLI. Do not expose this unauthenticated local service to the internet.

Only one speech generation runs at a time; concurrent requests receive429.
Requests and generated speech are not saved or logged by the service. Docker
limits: non-root, read-only filesystem/model mount, two CPUs, oneGiB RAM with no
extra swap, bounded temporary filesystem, dropped capabilities, no GPU access.

Sources: [Piper](https://github.com/OHF-Voice/piper1-gpl),
[voice model card](https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_US/ljspeech/high/MODEL_CARD).
