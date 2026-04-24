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
import manifest from "@decky/manifest";

// --- Types ---

interface StatusResult {
  status: string;
  daemon_running: boolean;
  daemon_pid: number | null;
}

interface Settings {
  auto_start: boolean;
  model: string;
  gpu_enabled: boolean;
  controller_primary: number;
  controller_secondary: number;
}

interface DependencyCheck {
  voxtype: boolean;
  model_downloaded: boolean;
}


// --- Backend callables ---

const getStatus = callable<[], StatusResult>("get_status");
const getSettings = callable<[], Settings>("get_settings");
const setSettings = callable<[settings: Settings], void>("set_settings");
const startDaemon = callable<[], boolean>("start_daemon");
const stopDaemon = callable<[], boolean>("stop_daemon");
const recordToggle = callable<[], boolean>("record_toggle");
const checkDependencies = callable<[], DependencyCheck>("check_dependencies");
const downloadModel = callable<[model_name: string], boolean>("download_model");

// --- Module-level mutable settings shared with the plugin-lifetime
// controller subscription. The UI updates this via setActiveSettings()
// whenever the user changes the PTT bindings; the subscription always
// reads the current value.
let activeSettings: Settings | null = null;
function setActiveSettings(s: Settings) {
  activeSettings = s;
}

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

// Steam Deck controller buttons — values match
// @decky/ui ControllerInputGamepadButton enum. Frontend subscribes to
// SteamClient.Input and calls record_toggle on press.
const BUTTON_OPTIONS = [
  { value: 33, label: "R4 (back grip)" },
  { value: 32, label: "L4 (back grip)" },
  { value: 45, label: "R5 (back grip)" },
  { value: 44, label: "L5 (back grip)" },
  { value: 25, label: "L3 (left stick click)" },
  { value: 41, label: "R3 (right stick click)" },
  { value: 28, label: "L2 (left trigger)" },
  { value: 29, label: "R2 (right trigger)" },
  { value: 30, label: "L1 (left shoulder)" },
  { value: 31, label: "R1 (right shoulder)" },
  { value: 0, label: "A" },
  { value: 1, label: "B" },
  { value: 2, label: "X" },
  { value: 3, label: "Y" },
  { value: 4, label: "D-Pad Up" },
  { value: 5, label: "D-Pad Right" },
  { value: 6, label: "D-Pad Down" },
  { value: 7, label: "D-Pad Left" },
  { value: 35, label: "View (⊟)" },
  { value: 36, label: "Menu (☰)" },
];

const SECONDARY_OPTIONS = [
  { value: -1, label: "None (single button)" },
  ...BUTTON_OPTIONS,
];

// Copy text to the system clipboard. The async Clipboard API rejects with
// NotAllowedError when invoked from a backend-event callback (no user
// activation, document not focused) — which is exactly our path. The
// legacy execCommand('copy') route works in Decky's CEF context and is
// the pattern other Decky plugins (decky-lsfg-vk) use.
async function copyTextToClipboard(text: string): Promise<boolean> {
  const input = document.createElement("input");
  input.value = text;
  input.style.position = "absolute";
  input.style.left = "-9999px";
  document.body.appendChild(input);
  try {
    input.focus();
    input.select();
    try {
      if (document.execCommand("copy")) return true;
    } catch {
      // fall through to async API
    }
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      return false;
    }
  } finally {
    document.body.removeChild(input);
  }
}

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
      } catch (e) {
        setError(String(e));
      }
    })();
  }, []);

  // Event listeners
  useEffect(() => {
    const statusUnsub = addEventListener<[s: string]>("voxtype_status", (s) => {
      setStatus(s);
      if (s === "stopped") setDaemonRunning(false);
      else setDaemonRunning(true);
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
      removeEventListener("voxtype_error", errorUnsub);
      removeEventListener("voxtype_model_downloaded", modelUnsub);
    };
  }, []);

  // Keep module-level activeSettings in sync with React state so the
  // plugin-lifetime controller subscription (in definePlugin) always
  // sees the latest PTT bindings.
  useEffect(() => {
    if (settings) setActiveSettings(settings);
  }, [settings]);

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
              label="PTT Button"
              rgOptions={BUTTON_OPTIONS.map((b) => ({ data: b.value, label: b.label }))}
              selectedOption={settings.controller_primary}
              onChange={(opt) => handleSettingsChange({ controller_primary: opt.data })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <DropdownItem
              label="PTT Chord (optional)"
              rgOptions={SECONDARY_OPTIONS.map((b) => ({ data: b.value, label: b.label }))}
              selectedOption={settings.controller_secondary}
              onChange={(opt) => handleSettingsChange({ controller_secondary: opt.data })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField
              label="Auto-start on boot"
              checked={settings.auto_start}
              onChange={(v) => handleSettingsChange({ auto_start: v })}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <ToggleField
              label="GPU acceleration (Vulkan)"
              description="Use the Vulkan-enabled voxtype binary for faster transcription."
              checked={settings.gpu_enabled}
              onChange={(v) => handleSettingsChange({ gpu_enabled: v })}
            />
          </PanelSectionRow>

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

  // Seed activeSettings so PTT works immediately — even before the user
  // first opens the Decky menu.
  getSettings()
    .then(setActiveSettings)
    .catch((e) => console.error("Voxtype: initial getSettings failed:", e));

  // Plugin-lifetime PTT subscription. Lives outside the React tree so
  // it survives the Decky menu closing (the UI component unmounts).
  const pressed = new Set<number>();
  let wasBoth = false;
  const controllerSub = SteamClient.Input.RegisterForControllerInputMessages(
    (_idx: number, button: number, isPressed: boolean) => {
      const s = activeSettings;
      if (!s) return;
      const primary = s.controller_primary;
      const secondary = s.controller_secondary ?? -1;
      if (primary < 0) return;
      if (button !== primary && button !== secondary) return;

      if (isPressed) pressed.add(button);
      else pressed.delete(button);

      if (secondary < 0) {
        if (isPressed && button === primary) recordToggle();
      } else {
        const bothNow = pressed.has(primary) && pressed.has(secondary);
        if (bothNow && !wasBoth) recordToggle();
        wasBoth = bothNow;
      }
    },
  );

  // Plugin-lifetime transcription handler so the clipboard write fires
  // regardless of whether the Decky menu is open.
  const completeUnsub = addEventListener<[text: string]>(
    "voxtype_transcription_complete",
    async (text) => {
      if (!text) {
        toaster.toast({ title: "Voxtype", body: "(empty transcription)" });
        return;
      }
      const ok = await copyTextToClipboard(text);
      const preview = text.length > 80 ? text.slice(0, 77) + "..." : text;
      toaster.toast({
        title: ok ? "Voxtype" : "Voxtype (clipboard failed)",
        body: preview,
      });
    },
  );

  // Plugin-lifetime status toast: notify the user when recording starts
  // so they know when to speak. Fires on every idle → recording
  // transition regardless of whether the Decky menu is open.
  let lastStatus: string = "stopped";
  const statusToastUnsub = addEventListener<[s: string]>(
    "voxtype_status",
    (s) => {
      if (s === "recording" && lastStatus !== "recording") {
        toaster.toast({
          title: "Voxtype",
          body: "Listening to voice input",
          duration: 1000,
        });
      }
      lastStatus = s;
    },
  );

  return {
    name: manifest.name,
    titleView: <div className={staticClasses.Title}>Voxtype</div>,
    content: <Content />,
    icon: <FaMicrophone />,
    onDismount() {
      console.log("Voxtype plugin unloading");
      controllerSub.unregister();
      removeEventListener("voxtype_transcription_complete", completeUnsub);
      removeEventListener("voxtype_status", statusToastUnsub);
    },
  };
});
