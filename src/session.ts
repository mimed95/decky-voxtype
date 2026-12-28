import { addEventListener, callable, removeEventListener, toaster } from "@decky/api";
import { Binding, Shortcut, shortcutLabel, usesNavigationButton } from "./shortcuts";
import { CopyState, TranscriptRef, Transcripts } from "./transcripts";

export type Status = "stopped" | "starting" | "idle" | "recording" | "transcribing";

interface Settings extends Binding {
  auto_start: boolean;
  model: string;
  gpu_enabled: boolean;
}

interface Dependencies {
  voxtype: boolean;
  gpu_active: boolean | null;
  gpu_paused: boolean;
  model_downloaded: boolean;
  download_progress: number | null;
}

interface Snapshot {
  status: Status;
  settings: Settings;
  deps: Dependencies;
  error: string;
  pending_transcript: TranscriptRef | null;
}

interface PanelState {
  status: Status;
  settings: Settings | null;
  deps: Dependencies | null;
  busy: boolean;
  recordingCommand: boolean;
  error: string;
  copyState: CopyState;
  controllerAvailable: boolean;
}

const getSnapshot = callable<[], Snapshot>("get_snapshot");
const setSettings = callable<[patch: Partial<Settings>], Snapshot>("set_settings");
const setEnabled = callable<[enabled: boolean], Snapshot>("set_enabled");
const recordStart = callable<[], boolean>("record_start");
const recordStop = callable<[], boolean>("record_stop");
const downloadModel = callable<[name: string], boolean>("download_model");
const cancelDownload = callable<[], boolean>("cancel_download");

// The panel unmounts whenever Quick Access closes. Keep controller state,
// downloads, clipboard handling and all backend listeners with the plugin.
export class Session {
  private state: PanelState = {
    status: "stopped",
    settings: null,
    deps: null,
    busy: false,
    recordingCommand: false,
    error: "",
    copyState: null,
    controllerAvailable: true,
  };
  private listeners = new Set<() => void>();
  private cleanup: Array<() => void> = [];
  private shortcut = new Shortcut();
  private statusVersion = 0;
  private checking = false;
  private checkTimer?: ReturnType<typeof setTimeout>;
  private downloadVersion = 0;
  private dependencyEvents: Partial<Dependencies> = {};
  private disposed = false;
  private transcripts = new Transcripts(
    (copyState) => this.update({ copyState }),
    (message) => this.notify(message),
  );

  snapshot = () => this.state;
  subscribe = (listener: () => void) => {
    if (!this.listeners.size && this.state.settings) {
      if (usesNavigationButton(this.state.settings)) this.shortcut.reset();
      void this.reconcile();
    }
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  private update(patch: Partial<PanelState>) {
    if (this.disposed) return;
    if (
      patch.status === "stopped" ||
      (patch.settings &&
        (patch.settings.controller_primary !== this.state.settings?.controller_primary ||
          patch.settings.controller_secondary !== this.state.settings?.controller_secondary))
    ) {
      this.shortcut.reset();
    }
    this.state = { ...this.state, ...patch };
    if (patch.status) this.scheduleCheck();
    this.listeners.forEach((listener) => listener());
  }

  // Decky replays pending RPCs on reconnect, but can drop event notifications.
  // Recheck transient states even when the panel is closed. No idle polling.
  private scheduleCheck() {
    const { status } = this.state;
    if (this.disposed || status === "idle" || status === "stopped") {
      clearTimeout(this.checkTimer);
      this.checkTimer = undefined;
    } else if (!this.checking && this.checkTimer === undefined) {
      this.checkTimer = setTimeout(() => {
        this.checkTimer = undefined;
        void this.reconcile();
      }, 5000);
    }
  }

  private async reconcile() {
    if (this.disposed || this.checking) return;
    const before = this.state;
    if (before.busy || before.recordingCommand) {
      this.scheduleCheck();
      return;
    }
    this.checking = true;
    try {
      const { pending_transcript, ...data } = await getSnapshot();
      // An event or optimistic edit that arrived in the meantime takes precedence.
      if (this.disposed || this.state !== before) return;
      if (data.status !== before.status) this.receiveStatus(data.status);
      this.update(data);
      this.transcripts.receive(pending_transcript);
    } catch (error) {
      if (this.state === before && this.listeners.size && !before.error) this.fail(error);
    } finally {
      this.checking = false;
      this.scheduleCheck();
    }
  }

  private updateDependencies(patch: Partial<Dependencies>) {
    if (this.state.busy) Object.assign(this.dependencyEvents, patch);
    if (this.state.deps) this.update({ deps: { ...this.state.deps, ...patch } });
  }

  private notify(body: string) {
    if (this.disposed) return;
    try {
      toaster.toast({ title: "Voxtype", body });
    } catch {
      // Steam can tear down the toast manager before it removes the plugin.
    }
  }

  private fail = (error: unknown) => {
    const detail = error instanceof Error ? error.message : typeof error === "string" ? error : "";
    const message = detail.trim() || "Voxtype could not complete the request. Please try again.";
    this.update({ error: message });
    this.notify(message);
  };

  private listen<T>(event: string, handler: (value: T) => void) {
    // A queued event can outlive unregistration. In particular, a previous
    // plugin instance must never overwrite the clipboard after a reload.
    const listener = addEventListener<[T]>(event, (value) => {
      if (!this.disposed) handler(value);
    });
    this.cleanup.push(() => removeEventListener(event, listener));
  }

  private receiveStatus(status: Status) {
    this.statusVersion++;
    if (this.state.status === status) return;
    if (status === "recording") {
      this.transcripts.clear();
      this.update({ status, error: "" });
      const key = this.state.settings && shortcutLabel(this.state.settings);
      this.notify(key ? `Listening. Press ${key} again to finish.` : "Listening. Press again to finish.");
    } else {
      this.update({ status });
    }
  }

  constructor() {
    this.listen<Status>("voxtype_status", (status) => this.receiveStatus(status));
    this.listen<string>("voxtype_error", this.fail);
    this.listen<boolean>("voxtype_gpu_active", (gpu_active) => this.updateDependencies({ gpu_active }));
    this.listen<number | null>("voxtype_download_progress", (download_progress) => {
      this.updateDependencies({ download_progress });
    });
    this.listen<string>("voxtype_model_downloaded", (model) => {
      if (!this.state.settings || this.state.settings.model === model) {
        this.updateDependencies({ download_progress: null, model_downloaded: true });
      }
      this.notify(`${model} is ready. Enable Voxtype to record.`);
    });
    this.listen<TranscriptRef | null>("voxtype_transcript_ready", (ref) => {
      this.transcripts.receive(ref, true);
    });

    try {
      const input = SteamClient.Input;
      const buttons = input.RegisterForControllerInputMessages((index, button, down) => {
        const { settings, status } = this.state;
        if (this.disposed || !settings || status === "stopped") return;
        if (this.listeners.size && usesNavigationButton(settings)) return;
        if (this.shortcut.pressed(index, button, down, settings)) void this.record();
      });
      this.cleanup.push(() => buttons.unregister());
    } catch {
      this.update({ controllerAvailable: false });
    }
    try {
      const devices = SteamClient.Input.RegisterForControllerListChanges?.(this.shortcut.reset);
      if (devices) this.cleanup.push(() => devices.unregister());
    } catch {
      // Older Steam builds only support the button subscription.
    }
    void this.load();
  }

  dispose = () => {
    this.disposed = true;
    clearTimeout(this.checkTimer);
    this.transcripts.clear();
    this.listeners.clear();
    for (const unsubscribe of this.cleanup) {
      try {
        unsubscribe();
      } catch {
        // Continue unregistering the other listeners if one is already gone.
      }
    }
    this.cleanup = [];
  };

  // Panel actions are serialized. A status or progress event may beat the
  // corresponding RPC reply, even during the first load after reconnecting.
  private async refresh(request: () => Promise<Snapshot>, optimistic?: Settings) {
    if (this.disposed || this.state.busy) return;
    const previous = this.state.settings;
    const version = this.statusVersion;
    const revision = this.transcripts.revision;
    this.dependencyEvents = {};
    this.update({ settings: optimistic ?? previous, busy: true, error: "" });
    try {
      const { pending_transcript, ...data } = await request();
      if (this.disposed) return;
      this.update({
        ...data,
        status: version === this.statusVersion ? data.status : this.state.status,
        deps: { ...data.deps, ...this.dependencyEvents },
        error: this.state.error || data.error,
      });
      if (this.transcripts.revision === revision) this.transcripts.receive(pending_transcript);
    } catch (error) {
      if (optimistic) this.update({ settings: previous });
      this.fail(error);
    } finally {
      this.update({ busy: false });
    }
  }

  load = () => this.refresh(getSnapshot);

  setEnabled = (enabled: boolean) => this.refresh(() => setEnabled(enabled));

  save = async (patch: Partial<Settings>) => {
    const previous = this.state.settings;
    if (!previous) return;
    if (patch.controller_primary === previous.controller_secondary)
      patch = { ...patch, controller_secondary: -1 };
    // Update the controller immediately, including when the menu closes
    // before persistence completes. Send only the fields that changed.
    await this.refresh(() => setSettings(patch), { ...previous, ...patch });
  };

  record = async (expected = this.state.status) => {
    const { status, recordingCommand } = this.state;
    if (
      this.disposed ||
      expected !== status ||
      recordingCommand ||
      (status !== "idle" && status !== "recording")
    )
      return;
    this.update({ recordingCommand: true, error: "" });
    try {
      const version = this.statusVersion;
      // A late Stop after an automatic timeout must never start the microphone.
      await (status === "idle" ? recordStart() : recordStop());
      if (!this.disposed && version === this.statusVersion) {
        // A missed automatic stop can leave a completed dictation waiting.
        // Reconcile just these fields so an in-flight remap stays intact.
        const revision = this.transcripts.revision;
        const latest = await getSnapshot();
        if (this.disposed || version !== this.statusVersion) return;
        this.receiveStatus(latest.status);
        if (revision === this.transcripts.revision) this.transcripts.receive(latest.pending_transcript);
      }
    } catch (error) {
      this.fail(error);
    } finally {
      this.update({ recordingCommand: false });
    }
  };

  download = async () => {
    const { settings, deps, busy } = this.state;
    if (!settings || !deps || busy || deps.download_progress !== null || this.state.status !== "stopped")
      return;
    const version = ++this.downloadVersion;
    this.update({ deps: { ...deps, download_progress: 0 }, error: "" });
    try {
      const ok = await downloadModel(settings.model);
      if (ok && version === this.downloadVersion && this.state.settings?.model === settings.model) {
        this.updateDependencies({ model_downloaded: true });
      }
    } catch (error) {
      if (version === this.downloadVersion) this.fail(error);
    } finally {
      if (version === this.downloadVersion) this.updateDependencies({ download_progress: null });
    }
  };

  cancel = () =>
    this.refresh(async () => {
      await cancelDownload();
      return getSnapshot();
    });

  retryCopy = () => this.transcripts.copy();
}
