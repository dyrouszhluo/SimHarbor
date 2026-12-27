// The app accepts only uniformly spaced numeric samples. The reference trace
// and the fitting algorithm are never loaded into the animation player.
export interface Playback {
  format: string;
  durationMs: number;
  progress: number[];
}

export function decodePlayback(text: string): Playback {
  const data = JSON.parse(text) as Playback;
  if (data?.format !== 'simharbor-playback/v1' || !Number.isFinite(data.durationMs) ||
    data.durationMs < 50 || data.durationMs > 5000 || !Array.isArray(data.progress) ||
    data.progress.length < 2 || data.progress.length > 601 || data.progress[0] !== 0 ||
    data.progress[data.progress.length - 1] !== 1 ||
    !data.progress.every((x: number) => Number.isFinite(x) && x >= -1 && x <= 2)) {
    throw new Error('Invalid SimHarborMotion.json');
  }
  return data;
}

export function interpolate(values: number[], t: number): number {
  const position = Math.max(0, Math.min(t, 1)) * (values.length - 1);
  const i = Math.min(Math.floor(position), values.length - 2);
  return values[i] + (values[i + 1] - values[i]) * (position - i);
}

// ArkUI scroll offsets land on physical pixels. A subpixel translation fades
// through the last pixel and changes when the screen appears to settle.
// Keep that last step for the endpoint while preserving intentional overshoot.
export function scrollPixels(progress: number, distance: number): number {
  const next = Math.round(progress * distance);
  return progress < 1 && next === distance ? distance - 1 : next;
}

// A layout hold ends on an actual refresh. That refresh is sample zero,
// even if the preceding frame was delayed past the requested hold time.
export class ReplayClock {
  private holdMs: number;
  private first: number = -1;
  private start: number = -1;
  private last: number = -1;

  constructor(holdMs: number) {
    this.holdMs = holdMs;
  }

  advance(ts: number): number | undefined {
    if (!Number.isFinite(ts) || ts < 0 || ts <= this.last) return undefined;
    this.last = ts;
    if (this.first < 0) this.first = ts;
    if ((ts - this.first) / 1e6 < this.holdMs) return undefined;
    if (this.start < 0) this.start = ts;
    return (ts - this.start) / 1e6;
  }
}
