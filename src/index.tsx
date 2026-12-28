import {
  ButtonItem,
  DropdownItem,
  PanelSection,
  PanelSectionRow,
  ToggleField,
  staticClasses,
} from "@decky/ui";
import { definePlugin } from "@decky/api";
import { useState, useSyncExternalStore } from "react";
import manifest from "@decky/manifest";

import { Session, Status } from "./session";
import { buttons, models as catalog } from "../py_modules/catalog.json";
import { shortcutLabel, usesNavigationButton } from "./shortcuts";

const statuses: Record<Status, { label: string; color: string }> = {
  stopped: { label: "Stopped", color: "#a9b5c3" },
  starting: { label: "Starting…", color: "#66c0f4" },
  idle: { label: "Ready", color: "#75d991" },
  recording: { label: "Recording", color: "#ff7272" },
  transcribing: { label: "Transcribing…", color: "#ffd275" },
};

const models = catalog.map(({ data, label, bytes }) => ({
  data,
  label,
  size: bytes >= 1e9 ? (bytes / 1e9).toFixed(2) + " GB" : Math.round(bytes / 1e6) + " MB",
}));

function Content({ session }: { session: Session }) {
  const panel = useSyncExternalStore(session.subscribe, session.snapshot);
  const [showSettings, setShowSettings] = useState(false);
  const { status, settings, deps, busy, error, recordingCommand } = panel;
  if (!settings || !deps) {
    return (
      <PanelSection title="Voxtype">
        <PanelSectionRow>
          {busy ? (
            "Loading…"
          ) : (
            <ButtonItem
              layout="below"
              description={error || "Could not load Voxtype."}
              onClick={session.load}
            >
              Retry
            </ButtonItem>
          )}
        </PanelSectionRow>
      </PanelSection>
    );
  }

  const enabled = status !== "stopped";
  const active = status === "recording" || status === "transcribing";
  const progress = deps.download_progress;
  const downloading = progress !== null;
  const lockModel = busy || downloading || recordingCommand || active || status === "starting";
  const key = shortcutLabel(settings);
  const closeFirst = usesNavigationButton(settings) ? "Close this panel. " : "";
  const model = models.find((m) => m.data === settings.model);
  const secondary = [
    { data: -1, label: "None (single button)" },
    ...buttons.filter((b) => b.data !== settings.controller_primary),
  ];

  return (
    <>
      <PanelSection title="Dictation">
        <PanelSectionRow>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }} role="status">
            <span
              style={{ width: 10, height: 10, borderRadius: "50%", background: statuses[status].color }}
            />
            {statuses[status].label} · {settings.model}
          </div>
        </PanelSectionRow>
        {!deps.voxtype ? (
          <PanelSectionRow>Voxtype is missing or cannot run. Reinstall the plugin.</PanelSectionRow>
        ) : downloading ? (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              description={
                progress === 100
                  ? `Verifying ${settings.model}…`
                  : `Downloading ${settings.model} · ${progress}% of ${model?.size}`
              }
              onClick={session.cancel}
              disabled={busy}
            >
              Cancel download
            </ButtonItem>
          </PanelSectionRow>
        ) : (
          !deps.model_downloaded && (
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                description="Download a speech model once, then enable Voxtype. Dictation works offline."
                onClick={session.download}
                disabled={busy}
              >
                {`Download ${settings.model} (${model?.size})`}
              </ButtonItem>
            </PanelSectionRow>
          )
        )}
        <PanelSectionRow>
          <ToggleField
            label="Enable Voxtype"
            checked={enabled}
            disabled={busy || downloading || (!enabled && (!deps.voxtype || !deps.model_downloaded))}
            onChange={session.setEnabled}
          />
        </PanelSectionRow>
        {enabled && (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              description={
                panel.controllerAvailable
                  ? `${closeFirst}Press ${key} once to start and again to finish. Paste the copied text in any field.`
                  : "Steam Input is unavailable. Use this button to start and finish."
              }
              onClick={() => session.record(status)}
              disabled={recordingCommand || status === "starting" || status === "transcribing"}
            >
              {status === "idle"
                ? "Start recording"
                : status === "recording"
                  ? "Stop and transcribe"
                  : statuses[status].label}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {panel.copyState && (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              onClick={session.retryCopy}
              disabled={panel.copyState === "copying"}
              description="Available for up to two minutes or until you start recording again."
            >
              {panel.copyState === "copying"
                ? "Copying…"
                : panel.copyState === "failed"
                  ? "Retry copy"
                  : "Copy last dictation"}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {error && (
          <PanelSectionRow>
            <div role="alert" style={{ color: "#ff9999", fontSize: 13, overflowWrap: "anywhere" }}>
              {error}
            </div>
          </PanelSectionRow>
        )}
      </PanelSection>

      <PanelSection>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => setShowSettings(!showSettings)}>
            {showSettings ? "Hide settings" : "Show settings"}
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      {showSettings && (
        <>
          <PanelSection title="How to dictate">
            <PanelSectionRow>
              <ol style={{ fontSize: 14, lineHeight: 1.5, paddingLeft: 20, margin: 0 }}>
                <li>Download a model and enable Voxtype.</li>
                <li>
                  {closeFirst}Press <strong>{key}</strong> once. Speak when you see “Listening”.
                </li>
                <li>
                  Press <strong>{key}</strong> again to finish, or wait for the 60-second limit.
                </li>
                <li>After “Copied to clipboard”, focus a text field and choose Paste.</li>
              </ol>
            </PanelSectionRow>
          </PanelSection>
          <PanelSection title="Settings">
            <PanelSectionRow>
              <DropdownItem
                label="Recording button"
                rgOptions={buttons}
                selectedOption={settings.controller_primary}
                disabled={busy}
                onChange={(option) => session.save({ controller_primary: option.data })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <DropdownItem
                label="Second button"
                description="Optional. Press both buttons together to start or finish."
                rgOptions={secondary}
                selectedOption={settings.controller_secondary}
                disabled={busy}
                onChange={(option) => session.save({ controller_secondary: option.data })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <DropdownItem
                label="Model"
                description="Multilingual models detect the language. Larger models use more memory."
                rgOptions={models}
                selectedOption={settings.model}
                disabled={lockModel}
                onChange={(option) => session.save({ model: option.data })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField
                label="GPU acceleration"
                description={
                  deps.gpu_paused && settings.gpu_enabled
                    ? "CPU selected after a GPU error. Switch this off and on to retry Vulkan."
                    : !enabled || !settings.gpu_enabled || deps.gpu_active === null
                      ? "Use Vulkan when available. Falls back to the CPU."
                      : deps.gpu_active
                        ? "Last transcription used Vulkan."
                        : "Vulkan unavailable. Last transcription used the CPU."
                }
                checked={settings.gpu_enabled}
                disabled={lockModel}
                onChange={(gpu_enabled) => session.save({ gpu_enabled })}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField
                label="Auto-start"
                description="Enable on plugin load if the selected model is installed."
                checked={settings.auto_start}
                disabled={busy}
                onChange={(auto_start) => session.save({ auto_start })}
              />
            </PanelSectionRow>
            {deps.model_downloaded && !downloading && (
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  description="Disable Voxtype first to replace a damaged model."
                  disabled={enabled || lockModel}
                  onClick={session.download}
                >
                  {`Re-download ${settings.model} (${model?.size})`}
                </ButtonItem>
              </PanelSectionRow>
            )}
          </PanelSection>
        </>
      )}
    </>
  );
}

export default definePlugin(() => {
  const session = new Session();
  return {
    name: manifest.name,
    titleView: <div className={staticClasses.Title}>Voxtype</div>,
    content: <Content session={session} />,
    icon: (
      <svg width="1em" height="1em" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
        <rect x="8" y="1" width="8" height="14" rx="4" />
        <path
          d="M4 10v1a8 8 0 0 0 16 0v-1M12 19v3m-4 0h8"
          stroke="currentColor"
          strokeWidth="2"
          fill="none"
        />
      </svg>
    ),
    onDismount: session.dispose,
  };
});
