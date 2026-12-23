import { describe, expect, it, vi } from "vitest";

import { ConfigSaveQueue } from "@/lib/configSaveQueue";
import type { Config } from "@/types/api";

class Refused extends Error {}

function queueWith(send: (patch: Partial<Config>) => Promise<Config>, retryDelays: number[] = []) {
  const stored: Partial<Config> = {};
  const sent = vi.fn(send);
  const queue = new ConfigSaveQueue({
    send: sent,
    isTransient: (error) => !(error instanceof Refused),
    onSaved: (_, patch) => void Object.assign(stored, patch),
    retryDelays,
  });
  return { queue, sent, stored };
}

const ok = async () => ({}) as Config;

describe("ConfigSaveQueue", () => {
  it("still sends a change that failed when a later one succeeds", async () => {
    let reachable = false;
    const { queue, sent, stored } = queueWith(async () => {
      if (!reachable) throw new Error("offline");
      return {} as Config;
    });
    queue.save({ recursive_scan: false });
    await vi.waitFor(() => expect(queue.getState().saving).toBe(false));
    expect(queue.getState()).toMatchObject({ unsaved: { recursive_scan: false } });
    expect(queue.getState().error).toBeInstanceOf(Error);

    reachable = true;
    queue.save({ rename: true });
    expect(await queue.flush()).toBe(true);
    expect(stored).toEqual({ recursive_scan: false, rename: true });
    expect(sent.mock.calls.map(([patch]) => patch)).toEqual([
      { recursive_scan: false },
      { recursive_scan: false },
      { rename: true },
    ]);
    expect(queue.getState()).toEqual({ unsaved: {}, saving: false, error: null });
  });

  it("keeps a refused change visible while others are saved, and reports it", async () => {
    const { queue, stored } = queueWith(async (patch) => {
      if (patch.max_file_size_mb === -1) throw new Refused();
      return {} as Config;
    });
    queue.save({ max_file_size_mb: -1 });
    queue.save({ rename: true });
    expect(await queue.flush()).toBe(false);
    expect(stored).toEqual({ rename: true });
    expect(queue.getState()).toMatchObject({ unsaved: { max_file_size_mb: -1 }, saving: false });
    expect(queue.getState().error).toBeInstanceOf(Refused);

    queue.save({ max_file_size_mb: 10 });
    expect(await queue.flush()).toBe(true);
    expect(stored).toEqual({ rename: true, max_file_size_mb: 10 });
    expect(queue.getState().error).toBeNull();
  });

  it("does not resurrect an older value of a field on retry", async () => {
    const { queue, stored } = queueWith(async (patch) => {
      if (patch.max_file_size_mb === -1) throw new Refused();
      return {} as Config;
    });
    queue.save({ max_file_size_mb: -1, rename: true });
    queue.save({ rename: false });
    await queue.flush();
    expect(queue.getState().unsaved).toEqual({ max_file_size_mb: -1 });
    queue.retry();
    await queue.flush();
    expect(stored).toEqual({ rename: false });
  });

  it("sends only the last of several waiting values for a field", async () => {
    const { queue, sent } = queueWith(ok);
    for (const image_quality of [70, 71, 72, 73]) queue.save({ image_quality });
    expect(queue.getState().unsaved).toEqual({ image_quality: 73 });
    expect(await queue.flush()).toBe(true);
    expect(sent.mock.calls.map(([patch]) => patch)).toEqual([
      { image_quality: 70 },
      { image_quality: 73 },
    ]);
  });

  it("waits for changes made while flushing", async () => {
    const { queue, stored } = queueWith(ok);
    queue.save({ rename: true });
    const flushed = queue.flush();
    queue.save({ sort: false });
    expect(await flushed).toBe(true);
    expect(stored).toEqual({ rename: true, sort: false });
  });

  it("retries an unreachable backend by itself before reporting it", async () => {
    let failures = 2;
    const { queue, sent } = queueWith(async () => {
      if (failures-- > 0) throw new Error("offline");
      return {} as Config;
    }, [1, 1, 1]);
    queue.save({ rename: true });
    expect(await queue.flush()).toBe(true);
    expect(sent).toHaveBeenCalledTimes(3);
  });
});
