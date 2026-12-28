import { callable } from "@decky/api";
import { copyText } from "./clipboard";

export interface TranscriptRef {
  id: string;
  expires_at: number;
}

export type CopyState = "available" | "copying" | "failed" | null;

const getTranscript = callable<[id: string], string | null>("get_transcript");
const acknowledge = callable<[id: string], boolean>("acknowledge_transcript");

// The backend owns the text until copy succeeds. A snapshot can recover a
// missed notification, but only a live event or a button press may copy it.
export class Transcripts {
  private current: TranscriptRef | null = null;
  private completed?: string;
  private copying = false;
  private timer?: ReturnType<typeof setTimeout>;
  revision = 0;

  constructor(
    private update: (state: CopyState) => void,
    private notify: (message: string) => void,
  ) {}

  clear() {
    this.revision++;
    clearTimeout(this.timer);
    this.current = null;
    this.copying = false;
    this.update(null);
  }

  receive(ref: TranscriptRef | null, live = false) {
    if (!ref) {
      if (this.current) this.clear();
      if (live) this.notify("No text received. Clipboard unchanged.");
      return;
    }
    const remaining = ref.expires_at - Date.now();
    if (remaining <= 0 || ref.id === this.completed || ref.id === this.current?.id) return;
    this.revision++;
    clearTimeout(this.timer);
    this.current = ref;
    this.copying = false;
    this.timer = setTimeout(() => this.clear(), remaining);
    if (live) void this.copy(true);
    else this.update("available");
  }

  async copy(automatic = false) {
    const ref = this.current;
    if (!ref || this.copying) return;
    this.copying = true;
    this.update("copying");
    const start = Date.now();
    try {
      const text = await getTranscript(ref.id);
      if (this.current !== ref) return;
      if (!text || ref.expires_at <= Date.now()) {
        this.clear();
        this.notify("Dictation expired. Clipboard unchanged.");
        return;
      }
      // A pending RPC can be replayed after reconnect. The clipboard may
      // already contain something else by the time the reply arrives.
      if (automatic && Date.now() - start > 3000) {
        this.update("available");
        return;
      }
      const copied = await copyText(text);
      if (this.current !== ref) return;
      if (copied) {
        this.completed = ref.id;
        this.clear();
        this.notify("Copied to clipboard. Paste in a text field.");
        // A lost acknowledgement must never cause a duplicate copy.
        void acknowledge(ref.id).catch(() => {});
        return;
      }
    } catch {
      // Neither RPC errors nor clipboard errors should expose the text.
    } finally {
      if (this.current === ref) this.copying = false;
    }
    if (this.current === ref) {
      this.update("failed");
      this.notify("Copy failed. Open Voxtype to retry.");
    }
  }
}
