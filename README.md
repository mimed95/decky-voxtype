# Voxtype — push-to-talk voice-to-text for Steam Deck Game Mode

Local voice dictation in Steam Deck's Game Mode. Press a controller button, speak, release — the transcription is written to the system clipboard, ready to paste with the on-screen keyboard or any text-field paste action. Runs fully offline using [whisper.cpp](https://github.com/ggerganov/whisper.cpp) under the hood via [voxtype](https://github.com/peteonrails/voxtype).

## How it works

1. The plugin subscribes to Steam Deck controller button events via `SteamClient.Input`.
2. When your configured button (or chord) is pressed, it tells the voxtype daemon to start/stop recording.
3. Voxtype transcribes the audio locally with a Whisper model and writes the result to `/run/user/<uid>/voxtype/last_transcription.txt`.
4. The plugin reads that file and copies the text to the system clipboard via the Web Clipboard API — the same mechanism other Decky plugins use.

No ydotool, wtype, or system packages required. The Vulkan build of voxtype is shipped as a second binary so GPU acceleration works on the Deck without any system modification.

## Setup

1. Install via Decky Loader. On first start, the plugin downloads the `base.en` Whisper model (~140 MB) — do this once from the Settings panel.
2. Open the plugin, flip **Enable Voxtype**.
3. Pick your PTT button in **Settings**. Defaults to **R4** (right back grip). Set **PTT Chord** if you want a two-button combo.
4. Press your PTT button. A "Listening to voice input" toast appears. Speak, press again. A toast with the transcription appears and the text is on your clipboard.

## Settings

| Setting | Default | Notes |
|---|---|---|
| Enable Voxtype | — | Starts/stops the daemon. |
| Auto-start on boot | On | Daemon starts automatically when the plugin loads. |
| Model | `base.en` | English-optimized 140 MB. Larger models available from the dropdown for better accuracy. |
| PTT Button | R4 | Any controller button except STEAM / QAM. |
| PTT Chord | None | Optional second button; when set, recording fires only when both are pressed. |
| GPU acceleration (Vulkan) | Off | Swaps the daemon to the Vulkan-enabled voxtype binary. Faster, especially for larger models. |

## Troubleshooting

- **"voxtype binary not found"** — the `remote_binary` fetch didn't complete. Reinstall the plugin or grab a prebuilt zip from the [Releases page](https://github.com/mimed95/decky-voxtype/releases).
- **Daemon crashes or toggle flips back to off** — check `/home/deck/homebrew/logs/decky-voxtype/voxtype-daemon.log` for the daemon's stdout/stderr. Plugin lifecycle events are in the numbered `.log` files in the same directory.
- **PTT presses don't do anything** — make sure the daemon is enabled. Also confirm the button isn't bound to a Steam Input chord that suppresses the raw press.
- **Clipboard doesn't update** — confirm the toast shows the expected text. If the transcription succeeded but clipboard is empty, the legacy clipboard fallback may have been rejected by the CEF context; reopen the Decky menu briefly so the plugin UI has focus.

## Development

Requires Node 20+ and pnpm 9.

```bash
pnpm install
pnpm run build         # rebuilds dist/index.js

# Package a ready-to-install zip (fetches voxtype binaries, assembles layout):
scripts/pack.sh ./dist-pkg

# Deploy to a Deck over SSH:
scp dist-pkg/decky-voxtype-*.zip deck@steamdeck:/home/deck/
ssh deck@steamdeck "cd /home/deck/homebrew/plugins && unzip -o /home/deck/decky-voxtype-*.zip"
```

CI (`.github/workflows/build.yml`) produces the same zip on every push; grab it as an Actions artifact for testing. Tagged pushes (`v*`) also upload to a GitHub Release.

## License

BSD-3-Clause. Voxtype is distributed separately under its own license — see [peteonrails/voxtype](https://github.com/peteonrails/voxtype).
