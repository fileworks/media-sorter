import type { Config } from "@/types/api";

type Patch = Partial<Config>;

interface Entry {
  sequence: number;
  patch: Patch;
}

export interface ConfigSaveState {
  /** Every change the backend has not confirmed, latest value per field. */
  unsaved: Patch;
  saving: boolean;
  /** Why the changes in `unsaved` are still there, or null while they are on their way. */
  error: unknown;
}

interface Options {
  send: (patch: Patch) => Promise<Config>;
  onSaved: (config: Config, patch: Patch) => void;
  /** Whether the failure says nothing about the change, so sending it again can work. */
  isTransient: (error: unknown) => boolean;
  retryDelays?: readonly number[];
}

const IDLE: ConfigSaveState = { unsaved: {}, saving: false, error: null };

function sameFields(left: Patch, right: Patch): boolean {
  const keys = Object.keys(left);
  return keys.length === Object.keys(right).length && keys.every((key) => key in right);
}

function without(patch: Patch, fields: Patch): Patch {
  return Object.fromEntries(Object.entries(patch).filter(([key]) => !(key in fields)));
}

/**
 * Settings changes on their way to the backend, in the order they were made.
 *
 * A change leaves this queue only when the backend confirmed it or a later change
 * to the same fields replaced it. Remembering just the latest request lost a failed
 * change as soon as the next one succeeded, and the plan was then built with a
 * setting the user had changed.
 */
export class ConfigSaveQueue {
  private state = IDLE;
  private readonly listeners = new Set<() => void>();
  private sequence = 0;
  private waiting: Entry[] = [];
  private sending: Entry | null = null;
  /** Refused by the backend; sending them again needs the user. */
  private refused: Entry[] = [];
  private error: unknown = null;
  /** The backend could not be reached; the next change or retry starts again. */
  private stalled = false;
  private run: Promise<void> | null = null;

  constructor(private readonly options: Options) {}

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  readonly getState = (): ConfigSaveState => this.state;

  save(patch: Patch): void {
    this.refused = this.refused.flatMap((entry) => {
      const rest = without(entry.patch, patch);
      return Object.keys(rest).length > 0 ? [{ ...entry, patch: rest }] : [];
    });
    const last = this.waiting[this.waiting.length - 1];
    // Dragging a slider produces dozens of these; only the last value matters.
    if (last !== undefined && sameFields(last.patch, patch)) last.patch = patch;
    else this.waiting.push({ sequence: ++this.sequence, patch });
    this.start();
  }

  /** Send whatever is left. Resolves to true once the backend holds every change. */
  async flush(): Promise<boolean> {
    // What failed while somebody waited has just been tried; what failed before
    // that deserves another attempt.
    if (this.run === null) this.retry();
    while (this.run !== null) await this.run;
    return this.waiting.length === 0 && this.refused.length === 0;
  }

  retry(): void {
    this.waiting = [...this.refused, ...this.waiting].sort((a, b) => a.sequence - b.sequence);
    this.refused = [];
    this.start();
  }

  private start(): void {
    if (this.run === null && this.waiting.length > 0) {
      this.run = this.drain();
    }
    this.publish();
  }

  private async drain(): Promise<void> {
    try {
      await this.sendWaiting();
    } finally {
      // Both in one step, so a change made meanwhile starts a run of its own.
      this.run = null;
      if (this.waiting.length > 0 && !this.stalled) this.start();
      else this.publish();
    }
  }

  private async sendWaiting(): Promise<void> {
    // A change still refused keeps its reason while others are saved.
    if (this.refused.length === 0) this.error = null;
    this.stalled = false;
    while (this.waiting.length > 0) {
      const entry = this.waiting.shift()!;
      this.sending = entry;
      this.publish();
      try {
        const config = await this.send(entry.patch);
        this.sending = null;
        this.options.onSaved(config, entry.patch);
      } catch (error) {
        this.sending = null;
        this.error = error;
        if (this.options.isTransient(error)) {
          this.waiting.unshift(entry);
          this.stalled = true;
          return;
        }
        // A later change may already have replaced part of what was refused.
        let patch = entry.patch;
        for (const later of this.waiting) patch = without(patch, later.patch);
        if (Object.keys(patch).length > 0) this.refused.push({ ...entry, patch });
      }
    }
  }

  private async send(patch: Patch): Promise<Config> {
    const delays = this.options.retryDelays ?? [1000, 2000, 4000];
    for (let attempt = 0; ; attempt += 1) {
      try {
        return await this.options.send(patch);
      } catch (error) {
        if (attempt >= delays.length || !this.options.isTransient(error)) throw error;
        await new Promise((resolve) => setTimeout(resolve, delays[attempt]));
      }
    }
  }

  private publish(): void {
    const entries = [
      ...this.refused,
      ...(this.sending ? [this.sending] : []),
      ...this.waiting,
    ].sort((a, b) => a.sequence - b.sequence);
    const unsaved: Patch = Object.assign({}, ...entries.map((entry) => entry.patch));
    const failed = this.refused.length > 0 || (this.run === null && this.waiting.length > 0);
    if (!failed && this.sending === null && this.waiting.length === 0) this.error = null;
    this.state =
      entries.length === 0 && this.run === null
        ? IDLE
        : { unsaved, saving: this.run !== null, error: failed ? this.error : null };
    for (const listener of this.listeners) listener();
  }
}
