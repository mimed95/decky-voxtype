import {
  ButtonItem,
  PanelSection,
  PanelSectionRow,
  ToggleField,
  DropdownItem,
  staticClasses,
} from "@decky/ui";
import {
  addEventListener,
  removeEventListener,
  callable,
  definePlugin,
  toaster,
} from "@decky/api";
import { useState, useEffect, Fragment } from "react";
import { FaMicrophone } from "react-icons/fa";

// --- Types ---

interface StatusResult {
  status: string;
  daemon_running: boolean;
  daemon_pid: number | null;
}

interface Settings {
  auto_start: boolean;
  model: string;
  language: string;
  output_mode: string;
  hotkey: string;
  gpu_enabled: boolean;
}

interface DependencyCheck {
  voxtype: boolean;
  model_downloaded: boolean;
}

interface PasteModeCheck {
  input_group: boolean;
  ydotoold_running: boolean;
  ydotool_installed: boolean;
}

// --- Backend callables ---

const getStatus = callable<[], StatusResult>("get_status");
const getSettings = callable<[], Settings>("get_settings");
const setSettings = callable<[settings: Settings], void>("set_settings");
const startDaemon = callable<[], boolean>("start_daemon");
const stopDaemon = callable<[], boolean>("stop_daemon");
const recordToggle = callable<[], boolean>("record_toggle");
const checkDependencies = callable<[], DependencyCheck>("check_dependencies");
const checkPasteModeReady = callable<[], PasteModeCheck>("check_paste_mode_ready");
const downloadModel = callable<[model_name: string], boolean>("download_model");

// --- Status colors ---

const STATUS_COLORS: Record<string, string> = {
  stopped: "#6c757d",
  idle: "#28a745",
  recording: "#dc3545",
  transcribing: "#ffc107",
};

const STATUS_LABELS: Record<string, string> = {
  stopped: "Stopped",
  idle: "Ready",
  recording: "Recording...",
  transcribing: "Transcribing...",
};

// --- Model display names ---

const MODEL_OPTIONS = [
  { value: "tiny.en", label: "Tiny (EN)" },
  { value: "tiny", label: "Tiny (Multi)" },
  { value: "base.en", label: "Base (EN)" },
  { value: "base", label: "Base (Multi)" },
  { value: "small.en", label: "Small (EN)" },
  { value: "small", label: "Small (Multi)" },
  { value: "medium.en", label: "Medium (EN)" },
];

const OUTPUT_OPTIONS = [
  { value: "clipboard", label: "Clipboard (manual paste)" },
  { value: "paste", label: "Auto-paste (Ctrl+V)" },
];

// --- Pulse animation style ---

const PULSE_STYLE = `
@keyframes decky-voxtype-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.4; }
}
`;

// --- Main QAM content ---

function Content() {
  const [status, setStatus] = useState<string>("stopped");
  const [daemonRunning, setDaemonRunning] = useState<boolean>(false);
  const [settings, setSettingsState] = useState<Settings | null>(null);
  const [showSettings, setShowSettings] = useState<boolean>(false);
  const [deps, setDeps] = useState<DependencyCheck | null>(null);
  const [pasteCheck, setPasteCheck] = useState<PasteModeCheck | null>(null);
  const [downloading, setDownloading] = useState<boolean>(false);
  const [error, setError] = useState<string>("");

  // Load initial state
  useEffect(() => {
    (async () => {
      try {
        const [statusRes, settingsRes, depsRes] = await Promise.all([
          getStatus(),
          getSettings(),
          checkDependencies(),
        ]);
        setStatus(statusRes.status);
        setDaemonRunning(statusRes.daemon_running);
        setSettingsState(settingsRes);
        setDeps(depsRes);

        if (settingsRes.output_mode === "paste") {
          const pc = await checkPasteModeReady();
          setPasteCheck(pc);
        }
      } catch (e) {
        setError(String(e));
      }
    })();
  }, []);

  // Event listeners
  useEffect(() => {
    const statusUnsub = addEventListener<[s: string]>("voxtype_status", (s) => {
      setStatus(s);
      setError("");
      if (s === "stopped") setDaemonRunning(false);
      else setDaemonRunning(true);
    });
    const completeUnsub = addEventListener<[]>("voxtype_transcription_complete", () => {
      const body = settings?.output_mode === "paste"
        ? "Transcription pasted"
        : "Transcription copied — press Ctrl+V to paste";
      toaster.toast({ title: "Voxtype", body });
    });
    const errorUnsub = addEventListener<[e: string]>("voxtype_error", (e) => {
      setError(e);
      toaster.toast({ title: "Voxtype Error", body: e });
    });
    const modelUnsub = addEventListener<[m: string]>("voxtype_model_downloaded", (m) => {
      setDownloading(false);
      toaster.toast({ title: "Voxtype", body: `Model ${m} downloaded` });
      checkDependencies()
        .then(setDeps)
        .catch((err) => console.error("Voxtype dependency check failed:", err));
    });

    return () => {
      removeEventListener("voxtype_status", statusUnsub);
      removeEventListener("voxtype_transcription_complete", completeUnsub);
      removeEventListener("voxtype_error", errorUnsub);
      removeEventListener("voxtype_model_downloaded", modelUnsub);
    };
  }, [settings?.output_mode]);

  const handleToggleDaemon = async (enabled: boolean) => {
    if (enabled) {
      const ok = await startDaemon();
      setDaemonRunning(ok);
    } else {
      await stopDaemon();
      setDaemonRunning(false);
      setStatus("stopped");
    }
  };

  const handleRecordToggle = async () => {
    await recordToggle();
  };

  const handleSettingsChange = async (partial: Partial<Settings>) => {
    if (!settings) return;
    const updated = { ...settings, ...partial };
    setSettingsState(updated);
    await setSettings(updated);

    if (partial.output_mode === "paste") {
      const pc = await checkPasteModeReady();
      setPasteCheck(pc);
    }
  };

  const handleDownloadModel = async () => {
    if (!settings) return;
    setDownloading(true);
    setError("");
    const ok = await downloadModel(settings.model);
    if (!ok) setDownloading(false);
  };

  const statusColor = STATUS_COLORS[status] || STATUS_COLORS.stopped;
  const statusLabel = STATUS_LABELS[status] || status;
  const isRecording = status === "recording";

  const pttLabel = status === "recording"
    ? "Stop Recording"
    : status === "transcribing"
    ? "Transcribing..."
    : "Push to Talk";

  return (
    <Fragment>
      <style>{PULSE_STYLE}</style>

      {/* Status */}
      <PanelSection title="Status">
        <PanelSectionRow>
          <div className="decky-voxtype-status" style={{ display: "flex", alignItems: "center", gap: "8px" }}>
            <span style={{
              display: "inline-block",
              width: "10px",
              height: "10px",
              borderRadius: "50%",
              backgroundColor: statusColor,
              animation: isRecording ? "decky-voxtype-pulse 1.2s ease-in-out infinite" : "none",
            }} />
            <span>{statusLabel}</span>
          </div>
        </PanelSectionRow>
        <PanelSectionRow>
          <ToggleField
            label="Enable Voxtype"
            checked={daemonRunning}
            onChange={handleToggleDaemon}
          />
        </PanelSectionRow>
      </PanelSection>

      {/* Push to Talk */}
      {daemonRunning && (
        <PanelSection title="Recording">
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              onClick={handleRecordToggle}
              disabled={status === "transcribing"}
            >
              {isRecording ? "\u23F9" : "\uD83C\uDF99"} {pttLabel}
            </ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      )}

      {/* Dependency warnings */}
      {deps && !deps.voxtype && (
        <PanelSection title="Setup Required">
          <PanelSectionRow>
            <div style={{ color: "#ffc107", fontSize: "13px" }}>
              voxtype binary not found. Please reinstall the plugin or place the binary in bin/.
            </div>
          </PanelSectionRow>
        </PanelSection>
      )}

      {deps && deps.voxtype && !deps.model_downloaded && (
        <PanelSection title="Model Required">
          <PanelSectionRow>
            <div style={{ color: "#ffc107", fontSize: "13px", marginBottom: "8px" }}>
              Model not downloaded yet. Download it to start transcribing.
            </div>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={handleDownloadModel} disabled={downloading}>
              {downloading ? "Downloading..." : `Download ${settings?.model || "base.en"}`}
            </ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      )}

      {/* Error */}
      {error && (
        <PanelSection>
          <PanelSectionRow>
            <div style={{ color: "#dc3545", fontSize: "12px" }}>{error}</div>
          </PanelSectionRow>
        </PanelSection>
      )}

      {/* Settings toggle */}
      <PanelSection>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => setShowSettings(!showSettings)}>
            {showSettings ? "Hide Settings" : "Show Settings"}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      {/* Settings panel */}
      {showSettings && settings && (
        <PanelSection title="Settings">
          <PanelSectionRow>
            <DropdownItem
              label="Model"
              rgOptions={MODEL_OPTIONS.map((m) => ({ data: m.value, label: m.label }))}
              selectedOption={settings.model}
              onChange={(opt) => handleSettingsChange({ model: opt.data })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <DropdownItem
              label="Output Mode"
              rgOptions={OUTPUT_OPTIONS.map((o) => ({ data: o.value, label: o.label }))}
              selectedOption={settings.output_mode}
              onChange={(opt) => handleSettingsChange({ output_mode: opt.data })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField
              label="GPU acceleration"
              checked={settings.gpu_enabled}
              onChange={(v) => handleSettingsChange({ gpu_enabled: v })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField
              label="Auto-start on boot"
              checked={settings.auto_start}
              onChange={(v) => handleSettingsChange({ auto_start: v })}
            />
          </PanelSectionRow>

          {/* Paste mode warnings */}
          {settings.output_mode === "paste" && pasteCheck && (
            <PanelSectionRow>
              <div className="decky-voxtype-paste-info" style={{ fontSize: "12px", color: "#ffc107" }}>
                {!pasteCheck.input_group && (
                  <div style={{ marginBottom: "4px" }}>
                    Run: <code>sudo usermod -aG input deck</code> then reboot.
                  </div>
                )}
                {!pasteCheck.ydotool_installed && (
                  <div style={{ marginBottom: "4px" }}>
                    ydotool not installed. Run: <code>sudo pacman -S ydotool</code>
                  </div>
                )}
                {pasteCheck.ydotool_installed && !pasteCheck.ydotoold_running && (
                  <div style={{ marginBottom: "4px" }}>
                    ydotoold not running. Run: <code>sudo systemctl enable --now ydotool</code>
                  </div>
                )}
                {pasteCheck.input_group && pasteCheck.ydotoold_running && (
                  <div style={{ color: "#28a745" }}>Paste mode ready.</div>
                )}
              </div>
            </PanelSectionRow>
          )}

          {/* Download model button */}
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={handleDownloadModel} disabled={downloading}>
              {downloading ? "Downloading..." : "Download Model"}
            </ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      )}
    </Fragment>
  );
}

export default definePlugin(() => {
  console.log("Voxtype plugin initializing");

  return {
    name: "Voxtype",
    titleView: <div className={staticClasses.Title}>Voxtype</div>,
    content: <Content />,
    icon: <FaMicrophone />,
    onDismount() {
      console.log("Voxtype plugin unloading");
    },
  };
});
