# Freefall for Windows

Talk, it clicks: a voice-and-screen agent for Windows 10 (2004+) and 11.
Press **Ctrl+Space** anywhere and just talk. Freefall watches your screen live
and works your apps while you speak, often before you finish the sentence. It's the open-source answer to OpenAI Skydive (macOS only,
ChatGPT Pro), and it works with any model.

## What you get

| | |
|---|---|
| **Live (Skydive-style)** | Press Ctrl+Space once: a realtime model (Gemini Live by default, or OpenAI Realtime) hears your microphone and watches the screen at the same time, and acts while you talk. Ctrl+D switches between talking and typing. The screen goes out up to 4 frames a second while it changes, and at least 1 a second. |
| **Push to talk** | The cheaper option: hold the shortcut while you speak, and it plans when you let go. |
| **Draws on screen** | Boxes, circles, arrows, ink, highlighter, numbered steps, labels and answer cards, placed over the real controls. One Esc clears them. They never go over a password field. |
| **Action speed** | Deliberate, Balanced or Fast: how visibly the pointer glides and how fast it types. It never changes what is done. |
| **Custom instructions** | "I use Chrome and Excel, prefer shortcuts": sent to the model as context. |
| **Timing** | After each request: milliseconds from when you finished talking to the first action. |
| **Four modes** | **Dry run** (default) plans and shows where it *would* click. **Guide** points and explains, and never acts. **Background** works inside one app without moving your pointer. **Drive** uses the real mouse and keyboard, after a consent screen that is shown every time. |
| **Companion** | A dot flies to where the agent is about to act, colored by mode, with a status pill at the bottom of the screen. It's hidden from screen capture, so the model never sees it. |
| **Confirmations** | Sending, deleting, paying and passwords stop for a *Do it / Don't* card. No answer counts as no. |
| **Stop** | Esc twice, the Stop button, or the tray menu ends everything at once. Moving the mouse takes over in Drive mode. |
| **Private sharing** | *Sharing → one app* sends only that app's windows (the rest is black), and only that app's buttons and fields are read. Password fields are never read. |
| **Any model** | OpenRouter, Anthropic, OpenAI, Gemini, DeepSeek, your ChatGPT plan through the Codex CLI, or a local model (Ollama, LM Studio, vLLM). Keys go in Windows Credential Manager, never in a file. |
| **Private voice** | Speech to text on your PC (Parakeet or Whisper, free, one download), or a cloud model. Spoken replies use Windows' own voices, offline. |

## Install

Download `Freefall-Setup-<version>.exe` from the latest **windows-app** run
under *Actions* (or a release), and run it. It installs per user, so no admin
is needed. It isn't code-signed yet, so the first time SmartScreen says
*Windows protected your PC*: click **More info → Run anyway**.

Setup walks you through what leaves your PC, picking a model and pasting its
key (or **Demo**, with no key), testing the microphone, and a dry run on your
real screen that clicks nothing.

## How it's built

```
Freefall.exe (Python)                         freefall-windows.exe --app (Rust)
 ├ window: WebView2 (pywebview), tray (pystray)   ├ capture: Windows.Graphics.Capture
 ├ push to talk: RegisterHotKey + key polling     ├ UI Automation (password fields never read)
 ├ microphone: WASAPI 24 kHz PCM16 (sounddevice)  ├ input: UIA patterns / window messages (Background),
 ├ companion overlay: click-through, hidden          SendInput (Drive, refused while you hold a modifier)
 │  from capture                                  ├ Esc twice + takeover: low-level hooks
 ├ keys: Windows Credential Manager (keyring)     └ JSON lines on stdin/stdout
 └ brain: `Freefall.exe --brain-serve`  ── ws://127.0.0.1:<random port> ──┘
          (Freefall's Python brain: planner, fast decisions, safety gate, STT)
```

- `freefall_win/controller.py` holds all app logic, with no GUI code, so it's tested on any OS.
- `clients/core/src/app.rs` is the engine's app mode: one long session, push-to-talk audio,
  interactive confirmations, Stop, drive only with `--drive-consent`, and
  screen frames only while a task runs (one a second, none when idle).

## Develop

```powershell
cd clients; cargo build --release -p freefall-windows; cd ..
python -m pip install ".[voice,local-stt]" -r windows-app/requirements.txt
cd windows-app; python -m freefall_win
```

Tests (any OS; the end-to-end ones run the real brain with a scripted model
and the real engine with simulated capture and input):

```
cargo build -p freefall-windows --manifest-path clients/Cargo.toml
python -m pytest windows-app/tests
```

`.github/workflows/windows-app.yml` runs them on Windows, bundles the app with
PyInstaller, smoke-tests the bundle and builds the Inno Setup installer.

## Known limits

- It hasn't run on a real Windows desktop yet. CI covers the engine, the app logic and the bundle, but not the WebView window, tray, hotkey or overlay on a signed-in desktop. Try it in Dry run first.
- Esc twice can't reach Freefall while an administrator window is in front (a Windows rule). Use the Stop button.
- `open "App"` isn't supported by the engine yet. Start the app yourself, or ask in Drive mode.
- Skydive runs on GPT-6.1 Terra, which only exists inside ChatGPT (no API). Live speed here depends on Gemini Live / OpenAI Realtime; the timing readout shows the real number on your PC.
- Live bills your Gemini key per minute of audio and video while it's on. Stop it when you're done, or use push to talk.

Based on [Freefall](https://github.com/walidboulanouar/freefall) (MIT). Not affiliated with OpenAI.
