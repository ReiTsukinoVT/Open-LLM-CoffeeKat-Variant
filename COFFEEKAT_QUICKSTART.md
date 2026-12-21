# CoffeeKat Quickstart (Local Ollama + Edge TTS)

Get CoffeeKat talking on your machine with a free local brain (Ollama) and a free natural voice (Microsoft Edge neural TTS). No API keys needed.

## Prerequisites

- [uv](https://docs.astral.sh/uv/) and this project's dependencies installed (`uv sync`)
- [Ollama](https://ollama.com) installed and running
- An NVIDIA GPU with about 8 GB VRAM is plenty (for example the RTX 3070 in the stream PC)

## 4 quick steps

### 1. Pull a fast local model

```bash
ollama pull qwen2.5:7b
```

`llama3.1:8b` is an easy alternative (`ollama pull llama3.1:8b`; if you use it, change `model` under `ollama_llm` in `conf.yaml`). Both fit comfortably in 8 GB VRAM alongside OBS. Make sure Ollama is running (`ollama list` should respond) before starting the server.

### 2. Copy the CoffeeKat config into place

```bash
cp config_templates/conf.coffeekat.ollama.yaml conf.yaml
```

On Windows (PowerShell): `Copy-Item config_templates\conf.coffeekat.ollama.yaml conf.yaml`

This template already loads CoffeeKat as the startup character (name, persona, and the Great Debates tool), so you do not need to switch characters.

Optional, for pre-stream X debate topics:

```bash
cp data/debates_brief.example.json data/debates_brief.json
```

Edit `data/debates_brief.json` before a stream; CoffeeKat's debates tool reads it first. (`conf.yaml` and `data/debates_brief.json` are git-ignored, so your local edits stay private.)

### 3. Start the server

```bash
uv run run_server.py
```

Then open [http://localhost:12393](http://localhost:12393) in your browser. The first launch may take a moment while speech recognition models download.

### 4. Optional: mini-cat PNGtuber in OBS

- Route the audio output of the browser (or desktop client) running CoffeeKat into a virtual audio cable, such as [VB-Cable](https://vb-audio.com/Cable/).
- In **Veadotube Mini** (or PNGtuber+), set the microphone/input to that virtual cable. The mini-cat PNG will open its mouth automatically whenever CoffeeKat speaks.
- Add Veadotube Mini to OBS with a Window Capture (or Game Capture) source, and add the virtual cable as an audio source so viewers hear her.
- Tip: if you want to hear CoffeeKat yourself too, enable "Listen to this device" on the cable in Windows sound settings, or monitor it in OBS.

## Tweaking

- **Swap the Edge TTS voice:** change `voice` under `edge_tts` in `conf.yaml` to `'en-US-EmmaMultilingualNeural'` (brighter) or `'en-US-AriaNeural'` (snappier), then restart the server.
- **Upgrade the voice later:** local Kokoro (free, low VRAM, via `openai_tts`), ElevenLabs (`elevenlabs_tts`, paid, most expressive), or another cloud TTS. Switch `tts_model` and fill in that engine's section.
- **Upgrade the brain later:** a bigger Ollama model, or a cloud API such as the xAI API (billed separately from any X subscription).
