# MultiChat AI

**A Windows desktop AI reply assistant: it reads the chat window on your screen, turns the conversation into a structured record you can check, and drafts 1–3 replies you can send as-is — you edit them, you copy them, you press send.**

![license](https://img.shields.io/badge/license-MIT-blue)
![platform](https://img.shields.io/badge/platform-Windows-0078d4)
![python](https://img.shields.io/badge/python-3.11%2B-3776ab)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)

Windows only, one-to-one chats only. `multichat_core` is the shared core (contracts, analysis pipeline, boundary checks, injection guard, scene-based knowledge retrieval, long-term memory); `integrations/jev_windows` is the PySide6 client; `SKILL.md` and `references/` are the knowledge base that the core reads — not a second product.

## What it does not do

These are hard boundaries, not "not yet":

- **It never sends anything for you.** Every reply waits for your send key. The last thing the app does is put a draft into the input box, then stop.
- **It does not read WeChat / QQ databases, inject into processes, or reverse-engineer protocols.** It only reads the pixels of the window on screen, and the recognised text is yours to check.
- **There is no server.** No relay, no accounts, no cloud storage; conversations go only to the model provider you configure yourself.
- **It does not diagnose anyone and does not promise anything on your behalf.** What you get is editable wording, not a verdict, and never a claim about what the other person really thinks.

These features **do not exist and are not planned**:

- **Cloud image recognition** (sending chat screenshots to a third-party vision API). It needed a third-party key, never actually worked end to end, and blocked capture. Removed.
- **Chat trend candlestick charts.** They could only be fed by manually imported CSV, with no real data path. Removed.
- **Automatic update checks.** They pointed at an old repository with no release rights, so they could never fire. Removed.
- **Android / iOS / macOS clients.** All three were removed; see [docs/decisions.md](docs/decisions.md) for why.

## What it does

| Capability | Boundary |
| --- | --- |
| **Capture** | Captures the WeChat / QQ / TT Voice chat pane with Windows Graphics Capture and runs local OCR. One-to-one chats only — QQ group chats are blocked with a message. If the window is minimised it is restored without activation and pushed to the bottom of the z-order so capture can continue. |
| **Review** | Before analysis there is a "check this round" page where you fix misread characters and misattributed speakers; nothing counts until you confirm. |
| **Analysis** | Runs through the `multichat_core` pipeline: validate → boundary → strategy → knowledge retrieval → model call → parse → injection filter. |
| **Drafts** | 1–3 candidates per round, with an adjustable per-reply length limit (20–100 characters); edit in place or just copy. |
| **Fill** | Clicks the chat input box by pixel coordinate and pastes, then compares the input box pixels to confirm the text actually landed. **It never presses Enter.** |
| **Long-term memory** | Off by default. When enabled it stores a few compact fields per contact (relationship stage, goal, key events), encrypted field by field with Windows DPAPI, and every record can be forgotten individually or cleared wholesale. |
| **Knowledge base** | `SKILL.md` plus `references/`, retrieved per scene: only the 1–3 documents the current question needs, not the whole library in the prompt. |
| **Hotkeys** | `Ctrl+Alt+G` to summon; `Ctrl+R` re-analyse, `Ctrl+D` detailed analysis, `Ctrl+1~3` fill, `Alt+1~3` copy, `Esc` collapse, `F1` shortcut help. |
| **Tray** | Closing the window does not quit; capture keeps running in the tray, and the tray menu can resume analysis or quit. |
| **Single instance** | A named mutex; a second double-click does not start a second process, it brings the existing window forward. |

## Quick start

### Download (Windows)

No Python install needed: grab `multichat-ai-windows-preview.zip` from [Releases](https://github.com/xuezhilong0219-create/multichat-ai/releases/latest), extract it, **keep the whole folder together**, and run `multichat-ai-windows.exe` from inside it. The archive ships `SHA256SUMS.txt` if you want to verify it first.

### Run from source (Windows)

You need Windows 10 1903+ or Windows 11, and Python 3.11 or 3.12 (`rapidocr-onnxruntime` 1.4.x requires Python < 3.13).

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r integrations/jev_windows/requirements.txt
.venv\Scripts\python integrations/jev_windows/main.py
```

On first launch, open settings, fill in the model provider and key, then open a one-to-one WeChat / QQ / TT Voice window.

### Build

```bat
cd integrations/jev_windows
pyinstaller multichat.spec
```

`multichat.spec` produces an onedir build, not onefile (the bundle is large, and onefile would unpack on every launch); the output lands in `integrations/jev_windows/dist/`. The repository also ships `integrations/jev_windows/build.bat`, which installs dependencies, builds, copies LICENSE / NOTICE, and zips the result.

## Configuration

Pick the model provider in settings:

- **DeepSeek** (default)
- **OpenAI**
- **Anthropic**
- **Gemini**
- **Custom OpenAI-compatible gateway** (your own base URL and model name, which may point at a local vLLM / Ollama)

OpenRouter, Moonshot, Zhipu, Alibaba DashScope and SiliconFlow are also built in as OpenAI-compatible presets — each is just a different base URL and model name.

- **Keys stay on this machine.** Keys are written to the current user's environment (`HKCU\Environment`), never to a file, never to a log; all other settings live in `integrations/jev_windows/config.json`, which `.gitignore` excludes.
- **Empty means disabled.** With no key, no model call is made at all, and the UI says the key is missing instead of failing silently.
- Strategy judgement and reply drafting can use separate keys; with the strategy key empty, DeepSeek and custom OpenAI-compatible sources reuse the drafting key (other sources need their own). Settings only asks for these two — there is no third key (cloud vision was removed).

## Privacy and compliance

- **Local first.** Capture, OCR, the conversation buffer and de-duplication all happen on this machine; the buffer lives in memory only and is not written to disk. Only three things are written: settings in `integrations/jev_windows/config.json`, the log at `integrations/jev_windows/data/app.log` (rotated to `app.log.1` past 1 MB, with keys scrubbed before writing), and `integrations/jev_windows/data/memory.db` if you turn long-term memory on.
- **No server.** There is no server code in this repository, and no telemetry or usage reporting of any kind.
- **Only your chosen provider sees the text.** When you run an analysis, the checked conversation text, relationship background and prompt go to the provider you configured; how it handles them is governed by its own terms.
- **Long-term memory is DPAPI-encrypted.** Field-level encryption with Windows DPAPI: the ciphertext cannot be opened on another machine or by another user. The store itself is SQLite and is *not* encrypted as a whole — the documentation does not pretend otherwise.
- **Designed around PIPL's minimum-necessary and deletable principles.** Memory holds only the compact fields you consented to: no full transcripts, no keys, no third party's private data. You can forget one record or clear everything at any time, and deletion is always allowed.

The full statement is in [PRIVACY.md](PRIVACY.md).

## Known limitations

- Windows only.
- One-to-one chats only; QQ group chats are blocked with a prompt to switch to a friend conversation (WeChat and TT Voice group chats are not intercepted yet — see `docs/limits.md`).
- WeChat 4.0 / QQNT 9.x / TT Voice PC are supported; other versions may be recognised inaccurately.
- When display scaling is not 100%, fill coordinates can drift; the app tries common scale factors automatically (100% / 125% / 150% / 175% / 200% / 225% / 250% / 300%) and falls back to a pixel comparison after pasting. There is no settings page called "calibration".
- Filling is "pixel-coordinate click + screenshot comparison", not control-level automation, so a layout change in the target window can defeat it.
- OCR misreads characters, which is why the "check this round" page exists before analysis.
- Capture needs the window out of the minimised state; if it is minimised the app restores it without activation and pushes it to the bottom of the z-order — focus is not stolen, but the window is no longer minimised.

Each limitation's symptom, cause and verification method is in [docs/limits.md](docs/limits.md).

## Development

```bat
python -B scripts/validate_skill.py
python -B -m unittest discover -s tests
```

Architecture and how to extend it: [docs/architecture.md](docs/architecture.md). Contracts and golden fixtures: [contracts/README.md](contracts/README.md). The trade-offs behind this round of consolidation: [docs/decisions.md](docs/decisions.md).

## License

This repository's own code is MIT-licensed; see [LICENSE](LICENSE).

The release package ships no GPL component: the whole UI is drawn with plain PySide6 widgets defined in this repository, and PySide6 is LGPL-3.0 and dynamically linked, so the package as a whole is bound only by MIT and LGPL-3.0. Commercial use is allowed. The third-party component list and their licences are in [integrations/jev_windows/NOTICE](integrations/jev_windows/NOTICE).
