# Voxtype for Decky Loader

**Press R4 once, speak, then press R4 again.** Voxtype transcribes your speech on the Steam Deck and copies the result to the clipboard. Paste it into a search box, chat, or another text field in Game Mode.

The ZIP includes [Voxtype](https://github.com/peteonrails/voxtype), which runs Whisper on the CPU or with Vulkan acceleration. Download a speech model once, then dictation works offline.

## Install

1. Install [Decky Loader](https://decky.xyz/) on your Steam Deck.
2. Get the plugin ZIP named `decky-voxtype-v<version>.zip` from [Releases](https://github.com/mimed95/decky-voxtype/releases) or build it below. Keep the ZIP intact. GitHub’s source archives lack the compiled plugin.
3. In Game Mode, open Quick Access → Decky → Settings → General and turn on **Developer mode**.
4. Open **Developer**. Under **Install Plugin from ZIP File**, choose **Browse** and select the ZIP. Alternatively, paste the direct link to the release asset under **Install Plugin from URL**. Review the prompt and confirm.

## First recording

1. Open **Voxtype** in Decky. Choose **Download base.en** for English, or open **Show settings** and choose another model. The panel shows download progress and lets you cancel.
2. Turn on **Enable Voxtype** and wait for **Ready**. You can close the panel.
3. Press and release **R4** (the upper right back grip). Start speaking when **Listening** appears.
4. Press **R4** again to finish. A recording ends automatically after 60 seconds.
5. Wait for **Copied to clipboard**. Focus your destination and use **Paste** or press **Ctrl+V** on a keyboard.

You can also use **Start recording** and **Stop and transcribe** in the panel. Disabling Voxtype ends the current session and discards any unfinished recording.

## Settings

- **Recording button** changes the shortcut immediately. **Second button** adds an optional chord. Press both buttons together on one controller to start, and again to finish. If your shortcut uses A, B, X, Y, or the D-pad, close the Voxtype panel first so you can still navigate it.
- **Model** selects the local Whisper model. The default is `base.en`. English-only models end in `.en`. Multilingual models detect the spoken language. Choose a smaller model to reduce memory use and transcription time.
- **GPU acceleration** is off by default. Turn it on to let Voxtype choose a compatible Vulkan device. If none is available, Voxtype falls back to the CPU. After a successful recording the panel shows which device was used. If a GPU crash stops the daemon, enable Voxtype again and repeat the recording. The plugin uses the CPU until you toggle GPU acceleration off and on or reload the plugin.
- **Auto-start** starts Voxtype when Decky loads the plugin if the selected model is installed. It is on by default. Turn it off to enable Voxtype manually each time.

| Model family | English only | Multilingual | Approximate size per model |
| --- | --- | --- | ---: |
| Tiny | `tiny.en` | `tiny` | 78 MB |
| Base | `base.en` | `base` | 148 MB |
| Small | `small.en` | `small` | 488 MB |
| Medium | `medium.en` | `medium` | 1.53 GB |

Changing the model or GPU setting restarts an idle daemon. Selecting a model that still needs downloading stops the daemon until you download the model and enable Voxtype again. Other settings take effect without restarting the daemon.

**Upgrading from 0.2 or earlier** — This version corrects the reversed upper and lower grip assignments. Saved shortcuts follow the labels you selected. If you picked the opposite label as a workaround, reselect the physical grip you want.

## Privacy and storage

The microphone uses the system’s default input. Voxtype loads the model on demand and releases it after transcription. A private runtime directory keeps the plugin’s configuration, signals, and output separate from desktop Voxtype. The plugin turns off dictation history, failed recording storage, and desktop transcript notifications. It removes the temporary transcript files after reading them.

The plugin holds one pending dictation in memory for up to two minutes. It clears that result when a copy succeeds, a new recording starts, or the plugin unloads. Decky notifications and panel snapshots carry only a random result ID and expiry time. The panel requests the text separately and confirms a successful copy.

Anyone with access to your clipboard, clipboard history or Decky’s frontend debugging console may be able to read a dictation. Avoid dictating secrets.

The following paths assume Decky’s standard installation under `~/homebrew`.

| Contents | Location |
| --- | --- |
| Settings | `~/homebrew/settings/decky-voxtype/settings.json` |
| Downloaded models | `~/homebrew/data/decky-voxtype/models/` |
| Most recent daemon log | `~/homebrew/logs/decky-voxtype/voxtype-daemon.log` |

Downloads come from [ggerganov/whisper.cpp on Hugging Face](https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1). Each new file must match its expected size and SHA-256 before installation. After an interrupted download, the plugin reclaims its partial file on startup or before the next download. Existing compatible models in `$XDG_DATA_HOME/voxtype/models` or `~/.local/share/voxtype/models` can be reused in place. The plugin leaves the desktop configuration and models alone.

## Troubleshooting

| Symptom | What to try |
| --- | --- |
| Shortcut does nothing | Wait for **Ready**, then try **Start recording**. Check your Steam Input layout for conflicts or choose a chord. |
| No text appears | Check the default input, mute state and microphone level. Speak after **Listening** and press the shortcut again. Silence leaves the clipboard unchanged. |
| Copy failed | Open the panel and select **Retry copy** within two minutes, before starting another recording. |
| Decky disconnected during dictation | Reopen the panel within two minutes and select **Copy last dictation**. A recovered result waits for your click so it won’t replace newer clipboard contents. |
| Poor recognition | Choose a multilingual model if you speak a language other than English, or try a larger model. |
| Download fails | Check connectivity and free space. A repair needs room for a second copy until verification completes. |
| Daemon stops or transcription fails | Turn GPU acceleration off, try Tiny, and check the daemon log. For a damaged model, disable Voxtype and choose **Re-download** in settings. |
| Missing executable | Reinstall the complete plugin ZIP. |

When [reporting an issue](https://github.com/mimed95/decky-voxtype/issues), include your device, SteamOS and Decky versions, model, GPU setting and steps to reproduce it. Review logs for private data before sharing excerpts.

## Development

Use Node.js 24, pnpm 9.15.9, Python 3.11 or newer, and curl on Linux or macOS.

```sh
pnpm install --frozen-lockfile
pnpm test
pnpm run package
```

`pnpm test` checks TypeScript, builds the frontend, exercises the compiled bundle with a simulated Steam client, and runs Python process, settings, download, and packaging tests. `pnpm run watch` rebuilds the frontend with source maps.

`pnpm run package` produces `dist-pkg/decky-voxtype-v<version>.zip`. The packer downloads the pinned x86-64 AVX2 executable and verifies its SHA-256 even when cached. This build includes both CPU and runtime-loaded Vulkan support. The packaged manifest omits the download instructions so Decky only fetches the executable once as part of the archive. The model weights are separate.

To copy the ZIP to a Deck with SSH enabled, run `scripts/deploy.sh --copy-only` and install it through Decky. The default destination is `deck@steamdeck.local`. For another destination, use `scripts/deploy.sh my-deck --copy-only`. The script accepts SSH aliases and uses your normal SSH authentication.

For development, `scripts/deploy.sh deck@steamdeck.local` also extracts the ZIP and installs its contents into the plugin directory using remote sudo. Reload the plugin in Decky after a direct installation.

### Integration checks

After packaging on x86-64 Linux, run `pnpm run test:linux` with ALSA, eSpeak NG, and SoX installed. The test extracts the ZIP, synthesizes speech, feeds a virtual ALSA input, and checks transcription, a delayed Stop, silence, temporary file cleanup, and shutdown. It downloads the default Base English model into a temporary directory. Add `--model /path/to/ggml-tiny.en.bin` to use a local model from the catalog or `--vulkan` to allow Vulkan selection. Check the reported device to distinguish Vulkan from CPU fallback.

CI tests and packages pushes and pull requests. A manual workflow run also checks the executable and runs the Linux integration test. A tag push attaches the installable ZIP to a GitHub release.

Before a release, check the following on a physical Deck.

- Use the Quick Access panel to install a model. Close and reopen the panel while it downloads. Try cancelling once and restarting the download.
- Check L4, R4, L5, R5 and a two-button shortcut in a game. Change the shortcut without restarting. Holding a button should trigger only once.
- Dictate, paste in Game Mode, then record silence and check that the clipboard stays unchanged. Test the microphone after suspend and resume.
- Compare CPU and Vulkan with the same model. Check the 60-second cutoff and confirm that unloading the plugin stops its daemon.

## Credits, licenses and source

The [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin uses the [BSD 3-Clause license](LICENSE). The external Voxtype process is distributed unmodified. Its source, build recipe, and engine notices are separate from the plugin.

- [Voxtype 1.4.4 source](https://github.com/peteonrails/voxtype/tree/daff7e54d18e419ccf80ad98413ae8afd8bf943c), [AVX2 build recipe](https://github.com/peteonrails/voxtype/blob/daff7e54d18e419ccf80ad98413ae8afd8bf943c/Dockerfile.build), [release binaries](https://github.com/peteonrails/voxtype/releases/tag/v1.4.4), and [MIT notice](assets/licenses/voxtype.txt).
- [whisper.cpp](https://github.com/ggml-org/whisper.cpp) as bundled with [whisper-rs-sys 0.15.0](https://crates.io/crates/whisper-rs-sys/0.15.0), with its [MIT notice](assets/licenses/whisper.cpp.txt).
- [VoxASR source at the revision used by Voxtype](https://github.com/peteonrails/voxasr/tree/02fea00392590b616b1f5c12133272d2165de70f), [AGPLv3 text](assets/licenses/voxasr/LICENSE), [upstream licensing options](https://github.com/peteonrails/voxasr/blob/02fea00392590b616b1f5c12133272d2165de70f/LICENSE-COMMERCIAL.md), [third-party notices](assets/licenses/voxasr/NOTICE) and [provenance](https://github.com/peteonrails/voxasr/blob/02fea00392590b616b1f5c12133272d2165de70f/PROVENANCE.md).
