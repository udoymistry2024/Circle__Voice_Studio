# Circle Studio (`Circle__Voice_Studio`)

Expressive multilingual **Text-to-Speech & Voice Cloning Studio** built for **Windows**, **macOS**, **Linux**, **Android**, and **iOS**.

## Features
- **Expressive Multilingual TTS**: Supports Bengali, English, and mixed-language scripts with inline emotion tags (`[excited]`, `[calm]`, `[happy]`, `[whispers]`, etc.).
- **Live Streaming & Chunked Synthesis**: Automatically splits long scripts into natural chunks, removes tail artifacts, and streams audio live during generation.
- **Voice Cloning**: Upload reference audio right from desktop or mobile to clone custom voices on your connected Maya/TTS inference server.
- **Saved Takes Management**: Persistent on-device take library with instant playback, native Save/Share export, and delete/clear storage controls.
- **Multi-Platform Native Apps**:
  - **Windows**: Standalone `.exe` desktop app (`PyWebView` + `PyInstaller`)
  - **macOS**: Native `.app` / `.dmg` (`PyWebView` + `PyInstaller`)
  - **Linux**: Native `.deb` package (`GTK3` + `WebKit2`)
  - **Android**: Standalone `.apk` (`Capacitor`)
  - **iOS**: Standalone `.ipa` (`Capacitor`)

## Getting Started (Users)
1. Download the installer for your device from the **[Releases](../../releases)** page.
2. Launch **Circle Studio**.
3. Open **Settings / Connect** and paste your running TTS server URL (e.g. your Kaggle/ngrok URL or LAN address from `maya2_kaggle_server.ipynb`).

## Building Locally
- **Desktop / Web UI (`Python 3.10+`)**: `python desktop_app.py` (or `python web_app.py` for browser mode)
- **Linux `.deb`**: `bash build_scripts/build_linux_deb.sh`
- **Mobile (`Node 22+`)**:
  ```bash
  cd mobile_app
  npm install
  npm run sync
  ```

## License
Distributed under the [MIT License](LICENSE).
