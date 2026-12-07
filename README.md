<p align="center">
  <img src="New_Logo.png" alt="Circle Studio Logo" width="140" />
</p>

<h1 align="center">Circle Studio</h1>

<p align="center">
  Expressive multilingual <strong>Text-to-Speech &amp; Voice Cloning Studio</strong> for <strong>Windows</strong>, <strong>macOS</strong>, <strong>Linux</strong>, <strong>Android</strong>, and <strong>iOS</strong>.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-ea580c?style=flat-square" alt="MIT License" /></a>
  <a href="../../releases"><img src="https://img.shields.io/badge/Releases-Download%20Apps-dc2626?style=flat-square" alt="Download Releases" /></a>
</p>

---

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
1. Download the installer for your device from the **[Releases](../../releases)** page:
   - Windows: `Circle.Studio.exe` / `Circle Studio.exe`
   - macOS: `CircleStudio-macOS.dmg`
   - Linux (Ubuntu/Debian): `circle-studio_1.0.0_amd64.deb` (`sudo apt install ./circle-studio_1.0.0_amd64.deb`)
   - Android: `CircleStudio.apk`
   - iOS: `CircleStudio-iOS-unsigned.ipa`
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
