// Exercise the actual Rollup output against a minimal Decky/Steam host.
import { test } from "node:test";
import assert from "node:assert/strict";
import { setImmediate as tick } from "node:timers/promises";

let currentHost;
const jsx = (type, props) => ({ type, props });
globalThis.SP_JSX = { jsx, jsxs: jsx, Fragment: "Fragment" };
globalThis.SP_REACT = {
  useSyncExternalStore: (_, read) => read(),
  useState: () => [true, () => {}],
};
globalThis.DFL = {
  staticClasses: { Title: "title" },
  PanelSection: "Section",
  PanelSectionRow: "Row",
  ButtonItem: "Button",
  ToggleField: "Toggle",
  DropdownItem: "Dropdown",
};
globalThis.window = {
  __DECKY_SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED_deckyLoaderAPIInit: {
    connect: (version) => ({
      _version: version,
      callable:
        (name) =>
        (...args) =>
          currentHost.call(name, ...args),
      addEventListener: (name, fn) => {
        currentHost.events.set(name, fn);
        return fn;
      },
      removeEventListener: (name, fn) => {
        assert.equal(currentHost.events.get(name), fn);
        currentHost.events.delete(name);
      },
      toaster: { toast: (msg) => currentHost.toasts.push(msg.body) },
    }),
  },
};

const { default: createPlugin } = await import("../dist/index.js");

function host(t, settings = {}, overrides = {}) {
  const snapshot = {
    settings: {
      model: "base.en",
      controller_primary: 45,
      controller_secondary: -1,
      auto_start: true,
      gpu_enabled: false,
      ...settings,
    },
    deps: {
      voxtype: true,
      gpu_active: null,
      gpu_paused: false,
      model_downloaded: true,
      download_progress: null,
    },
    status: "idle",
    error: "",
    pending_transcript: null,
  };
  const ctx = (currentHost = {
    events: new Map(),
    toasts: [],
    toggles: 0,
    counter: 0,
    fetches: [],
    acknowledgements: [],
    snapshot,
    async call(name, ...args) {
      if (overrides[name]) return overrides[name](...args);
      switch (name) {
        case "get_snapshot":
          return structuredClone(snapshot);
        case "set_settings":
          Object.assign(snapshot.settings, args[0]);
          return structuredClone(snapshot);
        case "get_transcript":
          this.fetches.push(args[0]);
          return snapshot.pending_transcript?.id === args[0] ? this.text : null;
        case "acknowledge_transcript":
          this.acknowledgements.push(args[0]);
          if (snapshot.pending_transcript?.id !== args[0]) return false;
          snapshot.pending_transcript = null;
          return true;
        case "record_start":
        case "record_stop":
          this.toggles++;
          return true;
        default:
          throw new Error("Unexpected RPC " + name);
      }
    },
    emit(name, value) {
      this.events.get("voxtype_" + name)(value);
    },
    finish(text, live = true) {
      this.text = text;
      const ref = text ? { id: "result-" + ++this.counter, expires_at: Date.now() + 120000 } : null;
      snapshot.pending_transcript = ref;
      if (live) this.emit("transcript_ready", ref);
      return ref;
    },
    panel() {
      return this.plugin.content.type(this.plugin.content.props);
    },
    press(button, index = 0) {
      this.input(index, button, true);
    },
    release(button, index = 0) {
      this.input(index, button, false);
    },
  });
  globalThis.SteamClient = {
    Input: {
      RegisterForControllerInputMessages(fn) {
        ctx.input = fn;
        return {
          unregister: () => {
            ctx.input = null;
          },
        };
      },
      RegisterForControllerListChanges(fn) {
        ctx.devices = fn;
        return {
          unregister: () => {
            ctx.devices = null;
          },
        };
      },
    },
  };
  ctx.plugin = createPlugin();
  ctx.session = ctx.plugin.content.props.session;
  t.after(() => ctx.plugin.onDismount());
  return ctx;
}

function controls(node) {
  if (Array.isArray(node)) return node.flatMap(controls);
  if (!node?.props) return [];
  return [node.props, ...controls(node.props.children)];
}

test("bundle includes correct upper and lower grips, onboarding and model sizes", async (t) => {
  const h = host(t);
  await tick();
  const panel = controls(h.panel());
  const primary = panel.find((c) => c.label === "Recording button");
  assert.deepEqual(
    primary.rgOptions.slice(0, 4).map((b) => [b.label.slice(0, 2), b.data]),
    [
      ["R4", 45],
      ["L4", 44],
      ["R5", 33],
      ["L5", 32],
    ],
  );
  assert.equal(primary.selectedOption, 45);
  const secondary = panel.find((c) => c.label === "Second button");
  assert.ok(!secondary.rgOptions.some((b) => b.data === primary.selectedOption));
  assert.match(JSON.stringify(panel), /again to finish/);
  assert.match(JSON.stringify(panel), /Paste/);
  assert.match(JSON.stringify(panel), /148 MB/);
  assert.equal(panel.find((c) => c.label === "Model").rgOptions.length, 8);
});

test("works with the menu closed, filters repeats and ignores stopped/busy states", async (t) => {
  const h = host(t);
  await tick();
  h.press(33);
  h.press(45);
  await tick();
  h.press(45);
  h.release(45);
  assert.equal(h.toggles, 1);
  h.emit("status", "recording");
  h.emit("status", "recording");
  assert.equal(h.toasts.length, 1);
  assert.match(h.toasts[0], /R4 again/);
  h.press(45);
  await tick();
  assert.equal(h.toggles, 2);
  for (const status of ["transcribing", "stopped", "starting"]) {
    h.emit("status", status);
    h.release(45);
    h.press(45);
    await tick();
  }
  assert.equal(h.toggles, 2);
  h.plugin.onDismount();
  assert.equal(h.input, null);
  assert.equal(h.devices, null);
  assert.equal(h.events.size, 0);
});

test("chords need one controller, in either order, and clear on device changes", async (t) => {
  const h = host(t, { controller_secondary: 0 });
  await tick();
  h.press(45, 0);
  h.press(0, 1);
  assert.equal(h.toggles, 0);
  h.press(45, 1);
  await tick();
  h.press(45, 1);
  assert.equal(h.toggles, 1);
  h.press(0, 0);
  await tick();
  assert.equal(h.toggles, 2);
  h.release(45, 0);
  h.devices([]);
  h.press(45, 0);
  assert.equal(h.toggles, 2);
});

test("remapping takes effect before persistence and never inherits a held chord", async (t) => {
  let finish;
  const h = host(
    t,
    { controller_secondary: 44 },
    {
      set_settings: (patch) =>
        new Promise((resolve) => {
          assert.deepEqual(patch, { controller_primary: 32 });
          finish = () => resolve({ ...h.snapshot, settings: { ...h.snapshot.settings, ...patch } });
        }),
    },
  );
  await tick();
  h.press(44);
  const saved = h.session.save({ controller_primary: 32 });
  h.press(45);
  h.press(32);
  assert.equal(h.toggles, 0);
  h.press(44);
  assert.equal(h.toggles, 1);
  finish();
  await saved;
  h.release(32);
  h.press(32);
  assert.equal(h.toggles, 2);
});

test("failed settings writes restore the working binding", async (t) => {
  const h = host(
    t,
    {},
    {
      set_settings: async () => {
        throw new Error("disk full");
      },
    },
  );
  await tick();
  await h.session.save({ controller_primary: 44 });
  h.press(44);
  assert.equal(h.toggles, 0);
  h.press(45);
  assert.equal(h.toggles, 1);
  assert.ok(h.toasts.includes("disk full"));
});

test("newer status events win over a late initial snapshot", async (t) => {
  let finish;
  const h = host(
    t,
    {},
    {
      get_snapshot: () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    },
  );
  h.emit("status", "stopped");
  finish(h.snapshot);
  await tick();
  h.press(45);
  assert.equal(h.toggles, 0);
  assert.equal(h.session.snapshot().status, "stopped");
});

test("switching models refreshes requirements and failed downloads can retry", async (t) => {
  let calls = 0;
  const h = host(
    t,
    {},
    {
      set_settings: (patch) => {
        h.snapshot.settings.model = patch.model;
        h.snapshot.deps.model_downloaded = false;
        h.snapshot.status = "stopped";
        return structuredClone(h.snapshot);
      },
      download_model: async (name) => {
        assert.equal(name, "tiny");
        if (++calls === 1) throw new Error("offline");
        h.snapshot.deps.model_downloaded = true;
        h.emit("model_downloaded", name);
        return true;
      },
    },
  );
  await tick();
  await h.session.save({ model: "tiny" });
  assert.ok(controls(h.panel()).find((p) => p.label === "Enable Voxtype").disabled);
  await h.session.download();
  assert.equal(h.session.snapshot().deps.download_progress, null);
  assert.equal(h.session.snapshot().error, "offline");
  await h.session.download();
  assert.ok(h.session.snapshot().deps.model_downloaded);
  assert.equal(h.session.snapshot().error, "");
});

test("controller RPCs serialize and recover from rejections", async (t) => {
  let calls = 0;
  let reject;
  const h = host(
    t,
    {},
    {
      record_start: () =>
        ++calls === 1
          ? new Promise((_, no) => {
              reject = no;
            })
          : true,
    },
  );
  await tick();
  h.press(45);
  h.release(45);
  h.press(45);
  assert.equal(calls, 1);
  reject(new Error("disconnected"));
  await tick();
  h.release(45);
  h.press(45);
  assert.equal(calls, 2);
  assert.ok(h.toasts.includes("disconnected"));
});

function clipboard(t, allow = true) {
  const result = { writes: [], removed: 0, allow };
  for (const key of ["HTMLElement", "document", "navigator"]) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    t.after(() => {
      if (previous) Object.defineProperty(globalThis, key, previous);
      else delete globalThis[key];
    });
  }
  globalThis.HTMLElement = class {
    isConnected = true;
    style = {};
    focus() {
      document.activeElement = this;
    }
    select() {
      result.selected = this.value;
    }
    remove() {
      result.removed++;
    }
  };
  result.field = new HTMLElement();
  globalThis.document = {
    body: { appendChild() {} },
    activeElement: result.field,
    createElement(tag) {
      assert.equal(tag, "textarea");
      return new HTMLElement();
    },
    execCommand() {
      return false;
    },
  };
  Object.defineProperty(globalThis, "navigator", {
    configurable: true,
    value: {
      clipboard: {
        async writeText(text) {
          if (!result.allow) throw new Error("denied");
          result.writes.push(text);
        },
      },
    },
  });
  return result;
}

test("clipboard preserves multiline text and focus, with a manual retry on denial", async (t) => {
  const h = host(t);
  const clip = clipboard(t, false);
  await tick();
  const text = "hello\nMünchen 🦋";
  const ref = h.finish(text);
  await tick();
  assert.equal(clip.selected, text);
  assert.equal(document.activeElement, clip.field);
  assert.equal(clip.removed, 1);
  assert.equal(h.session.snapshot().copyState, "failed");
  assert.deepEqual(h.acknowledgements, []);
  clip.allow = true;
  await controls(h.panel())
    .find((p) => p.children === "Retry copy")
    .onClick();
  await tick();
  assert.deepEqual(clip.writes, [text]);
  assert.equal(h.session.snapshot().copyState, null);
  assert.deepEqual(h.acknowledgements, [ref.id]);
  h.finish("");
  await tick();
  assert.deepEqual(clip.writes, [text]);
  assert.equal(clip.removed, 2);
});

test("a missed transcript is offered on reopen without overwriting a newer clipboard", async (t) => {
  const h = host(t);
  const clip = clipboard(t);
  await tick();
  const ref = h.finish("disconnected", false);
  const close = h.session.subscribe(() => {});
  await tick();
  assert.deepEqual(h.fetches, []);
  assert.deepEqual(clip.writes, []);
  assert.ok(!JSON.stringify(h.session.snapshot()).includes("disconnected"));
  const button = controls(h.panel()).find((p) => p.children === "Copy last dictation");
  await Promise.all([button.onClick(), button.onClick()]);
  assert.deepEqual(clip.writes, ["disconnected"]);
  assert.deepEqual(h.fetches, [ref.id]);
  assert.deepEqual(h.acknowledgements, [ref.id]);
  assert.equal(h.session.snapshot().copyState, null);
  close();
});

test("duplicate events and a lost acknowledgement cannot repeat a clipboard write", async (t) => {
  const h = host(
    t,
    {},
    {
      acknowledge_transcript: async () => {
        throw new Error("offline");
      },
    },
  );
  const clip = clipboard(t);
  await tick();
  const ref = h.finish("only once");
  h.emit("transcript_ready", ref);
  await tick();
  h.emit("transcript_ready", ref);
  const close = h.session.subscribe(() => {});
  await tick();
  close();
  assert.deepEqual(h.fetches, [ref.id]);
  assert.deepEqual(clip.writes, ["only once"]);
  assert.equal(h.session.snapshot().copyState, null);
});

test("a transcript fetch replayed after disconnection needs a fresh click", async (t) => {
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: 10000 });
  const h = host(t);
  const clip = clipboard(t);
  await tick();
  h.finish("late");
  t.mock.timers.tick(5000);
  await tick();
  assert.deepEqual(clip.writes, []);
  assert.equal(h.session.snapshot().copyState, "available");
  await h.session.retryCopy();
  assert.deepEqual(clip.writes, ["late"]);
});

test("a transcript fetch cannot outlive a new recording, expiry or unload", async (t) => {
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: 10000 });
  const h = host(t);
  const clip = clipboard(t);
  await tick();
  h.finish("old");
  h.emit("status", "recording");
  await tick();
  h.emit("status", "idle");
  h.finish("expired");
  t.mock.timers.tick(121000);
  await tick();
  assert.equal(h.session.snapshot().copyState, null);
  h.finish("unloaded");
  h.plugin.onDismount();
  await tick();
  assert.deepEqual(clip.writes, []);
  assert.deepEqual(h.acknowledgements, []);
});

test("a fetch failure stays retryable without displaying the exception text", async (t) => {
  const h = host(
    t,
    {},
    {
      get_transcript: async () => {
        throw new Error("sensitive exception");
      },
    },
  );
  const clip = clipboard(t);
  await tick();
  h.finish("sensitive");
  await tick();
  assert.equal(h.session.snapshot().copyState, "failed");
  assert.deepEqual(clip.writes, []);
  assert.deepEqual(h.acknowledgements, []);
  assert.doesNotMatch(JSON.stringify(h.toasts), /sensitive/);
});

test("face buttons navigate the visible panel and record after it closes", async (t) => {
  const h = host(t, { controller_primary: 0 });
  await tick();
  const close = h.session.subscribe(() => {});
  assert.match(JSON.stringify(controls(h.panel())), /Close this panel/);
  h.press(0);
  h.release(0);
  assert.equal(h.toggles, 0);
  close();
  h.press(0);
  await tick();
  assert.equal(h.toggles, 1);
});

test("Menu and View also work on controllers reporting Start and Select", async (t) => {
  const h = host(t, { controller_primary: 35, controller_secondary: 36 });
  await tick();
  h.press(8);
  h.press(9);
  await tick();
  h.release(8);
  h.release(9);
  h.press(36);
  h.press(35);
  await tick();
  assert.equal(h.toggles, 2);
});

test("the download stays cancellable across panel mounts and saves", async (t) => {
  let finish;
  let finishSave;
  const h = host(
    t,
    {},
    {
      download_model: () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
      cancel_download: async () => {
        h.snapshot.deps.download_progress = null;
        h.emit("download_progress", null);
        finish(false);
        return true;
      },
      set_settings: (patch) =>
        new Promise((resolve) => {
          h.snapshot.settings = { ...h.snapshot.settings, ...patch };
          const response = structuredClone(h.snapshot);
          finishSave = () => resolve(response);
        }),
    },
  );
  h.snapshot.status = "stopped";
  // Wait for the initial snapshot before disabling the daemon.
  await tick();
  h.emit("status", "stopped");
  const download = h.session.download();
  h.snapshot.deps.download_progress = 37;
  h.emit("download_progress", 37);
  const close = h.session.subscribe(() => {});
  assert.ok(controls(h.panel()).find((p) => p.label === "Enable Voxtype").disabled);
  assert.ok(controls(h.panel()).find((p) => p.label === "Model").disabled);
  assert.match(JSON.stringify(h.panel()), /37% of 148 MB/);
  close();
  const save = h.session.save({ controller_primary: 32 });
  h.emit("download_progress", 79);
  finishSave();
  await save;
  assert.equal(h.session.snapshot().deps.download_progress, 79);
  await controls(h.panel())
    .find((p) => p.children === "Cancel download")
    .onClick();
  await download;
  assert.equal(h.session.snapshot().deps.download_progress, null);
  assert.ok(h.session.snapshot().deps.model_downloaded);
  assert.equal(h.session.snapshot().settings.controller_primary, 32);
  assert.equal(h.session.snapshot().error, "");
});

test("a stale rejected recording cannot roll back a remap or a newer status", async (t) => {
  let finish;
  const overrides = { record_start: () => false };
  const h = host(t, {}, overrides);
  await tick();
  const old = structuredClone(h.snapshot);
  overrides.get_snapshot = () =>
    new Promise((resolve) => {
      finish = () => resolve({ ...old, status: "stopped" });
    });
  const record = h.session.record();
  await tick();
  await h.session.save({ controller_primary: 44 });
  h.emit("status", "recording");
  finish();
  await record;
  assert.equal(h.session.snapshot().status, "recording");
  assert.equal(h.session.snapshot().settings.controller_primary, 44);
});

test("model completion wins over a late initial download snapshot", async (t) => {
  let finish;
  const h = host(
    t,
    {},
    {
      get_snapshot: () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    },
  );
  const old = structuredClone(h.snapshot);
  old.deps = { ...old.deps, download_progress: 82, model_downloaded: false };
  h.emit("download_progress", 100);
  h.emit("model_downloaded", "base.en");
  finish(old);
  await tick();
  assert.ok(h.session.snapshot().deps.model_downloaded);
  assert.equal(h.session.snapshot().deps.download_progress, null);
});

test("disabling a held shortcut clears it even when the status event is missed", async (t) => {
  const h = host(
    t,
    {},
    {
      set_enabled: (enabled) => ({ ...h.snapshot, status: enabled ? "idle" : "stopped" }),
    },
  );
  await tick();
  h.press(45);
  await tick();
  assert.equal(h.toggles, 1);
  await h.session.setEnabled(false);
  h.release(45);
  await h.session.setEnabled(true);
  h.press(45);
  assert.equal(h.toggles, 2);
});

test("initial request failure offers a working retry and sticky backend errors", async (t) => {
  let calls = 0;
  const h = host(
    t,
    {},
    {
      get_snapshot: async () => {
        if (++calls === 1) throw new Error("offline");
        return { ...h.snapshot, status: "stopped", error: "Cannot start Voxtype" };
      },
    },
  );
  await tick();
  const retry = controls(h.panel()).find((p) => p.children === "Retry");
  assert.equal(retry.description, "offline");
  await retry.onClick();
  assert.equal(h.session.snapshot().error, "Cannot start Voxtype");
  assert.equal(h.session.snapshot().status, "stopped");
});

test("a Stop click after the backend's automatic stop never starts another recording", async (t) => {
  const calls = [];
  const h = host(
    t,
    {},
    {
      record_start: () => calls.push("start"),
      record_stop: () => {
        calls.push("stop");
        return false;
      },
      record_toggle: () => calls.push("toggle"),
    },
  );
  await tick();
  h.emit("status", "recording");
  const stop = controls(h.panel()).find((p) => p.children === "Stop and transcribe");
  // The backend has reached its time limit. Its idle notification is late.
  h.snapshot.status = "idle";
  h.finish("timeout", false);
  await stop.onClick();
  assert.deepEqual(calls, ["stop"]);
  assert.equal(h.session.snapshot().status, "idle");
  assert.ok(controls(h.panel()).some((p) => p.children === "Copy last dictation"));
  assert.deepEqual(h.fetches, []);
  // React may also dispatch a click captured before a rerender.
  await stop.onClick();
  assert.deepEqual(calls, ["stop"]);
});

test("a grip press uses the observed recording intent and catches up on missed acknowledgements", async (t) => {
  const calls = [];
  const h = host(
    t,
    {},
    {
      record_start: () => {
        calls.push("start");
        h.snapshot.status = "recording";
        return true;
      },
      record_stop: () => {
        calls.push("stop");
        return false;
      },
    },
  );
  await tick();
  h.press(45);
  h.release(45);
  await tick();
  assert.equal(h.session.snapshot().status, "recording");
  h.snapshot.status = "idle";
  h.press(45);
  await tick();
  assert.deepEqual(calls, ["start", "stop"]);
  assert.equal(h.session.snapshot().status, "idle");
});

test("a missed idle event is reconciled on panel reopen", async (t) => {
  const h = host(t);
  await tick();
  h.emit("status", "transcribing");
  h.snapshot.status = "idle";
  const close = h.session.subscribe(() => {});
  await tick();
  assert.equal(h.session.snapshot().status, "idle");
  close();
  h.press(45);
  await tick();
  assert.equal(h.toggles, 1);
});

test("background checks recover missed transitions and stop when idle or disposed", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let requests = 0;
  const h = host(t);
  await tick();
  const call = h.call.bind(h);
  h.call = (name, ...args) => {
    if (name === "get_snapshot") requests++;
    return call(name, ...args);
  };
  for (const status of ["starting", "recording", "transcribing"]) {
    h.emit("status", status);
    t.mock.timers.tick(10000);
    await tick();
    assert.equal(h.session.snapshot().status, "idle");
  }
  t.mock.timers.tick(60000);
  assert.equal(requests, 3);
  h.emit("status", "starting");
  h.plugin.onDismount();
  t.mock.timers.tick(60000);
  assert.equal(requests, 3);
});

test("a late panel refresh cannot roll back a new binding or recording event", async (t) => {
  const h = host(t);
  await tick();
  let finish;
  const call = h.call.bind(h);
  const old = structuredClone(h.snapshot);
  h.call = (name, ...args) =>
    name === "get_snapshot"
      ? new Promise((resolve) => {
          finish = () => resolve(old);
        })
      : call(name, ...args);
  const close = h.session.subscribe(() => {});
  await h.session.save({ controller_primary: 44 });
  h.emit("status", "recording");
  finish();
  await tick();
  assert.equal(h.session.snapshot().settings.controller_primary, 44);
  assert.equal(h.session.snapshot().status, "recording");
  close();
});

test("a Decky error with no message still displays a usable Retry button", async (t) => {
  let calls = 0;
  const h = host(
    t,
    {},
    {
      get_snapshot: async () => {
        if (++calls === 1) throw new Error("");
        return structuredClone(h.snapshot);
      },
    },
  );
  await tick();
  const retry = controls(h.panel()).find((p) => p.children === "Retry");
  assert.ok(retry?.description.trim());
  await retry.onClick();
  assert.equal(h.session.snapshot().status, "idle");
  assert.equal(h.session.snapshot().error, "");
});

test("a dismounted plugin cannot issue further commands through its old controller callback", async (t) => {
  const h = host(t);
  await tick();
  const savedInput = h.input;
  h.plugin.onDismount();
  savedInput(0, 45, true);
  assert.equal(h.toggles, 0);
});

test("a delayed transcript from a previous plugin instance cannot touch the clipboard", async (t) => {
  const h = host(t);
  await tick();
  const deliver = h.events.get("voxtype_transcript_ready");
  const previous = globalThis.document;
  let attempts = 0;
  globalThis.document = {
    createElement() {
      attempts++;
      throw new Error("unexpected clipboard access");
    },
  };
  t.after(() => (globalThis.document = previous));
  h.plugin.onDismount();
  deliver({ id: "old", expires_at: Date.now() + 120000 });
  await tick();
  assert.equal(attempts, 0);
  assert.deepEqual(h.fetches, []);
  assert.deepEqual(h.toasts, []);
});

test("the acceleration switch reports the device that actually ran", async (t) => {
  const h = host(t, { gpu_enabled: true });
  await tick();
  const field = () => controls(h.panel()).find((p) => p.label === "GPU acceleration");
  assert.match(field().description, /when available/);
  h.emit("gpu_active", false);
  assert.match(field().description, /used the CPU/);
  assert.ok(field().checked);
  h.emit("gpu_active", true);
  assert.match(field().description, /used Vulkan/);
  h.snapshot.deps.gpu_paused = true;
  await h.session.load();
  assert.match(field().description, /retry Vulkan/);
});
