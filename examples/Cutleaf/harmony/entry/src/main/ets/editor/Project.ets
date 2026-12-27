// Source milliseconds are exact across speed changes. Only the displayed clock and
// the export plan use the playback rate. Neighbouring clips must never overlap.
export const SOURCE_MS = 8000;
const MIN_CLIP_MS = 250;

export function timecode(milliseconds: number): string {
  const cs = Math.round(milliseconds / 10);
  return Math.floor(cs / 6000).toString().padStart(2, '0') + ':' +
    (Math.floor(cs / 100) % 60).toString().padStart(2, '0') + '.' +
    (cs % 100).toString().padStart(2, '0');
}

export class Clip {
  readonly start: number;
  readonly end: number;
  constructor(start: number, end: number) {
    this.start = start;
    this.end = end;
  }

  get length(): number {
    return this.end - this.start;
  }
}

export class Project {
  clips: Clip[] = [new Clip(0, SOURCE_MS)];
  selected: number = 0;
  cursor: number = SOURCE_MS / 2;
  speed: number = 1;
  crop: string = '16:9';
  filter: string = 'Original';
  brightness: number = 0;
  contrast: number = 0;
  saturation: number = 0;
  muted: boolean = false;

  copy(): Project {
    const next = new Project();
    next.clips = this.clips.slice();
    next.selected = this.selected;
    next.cursor = this.cursor;
    next.speed = this.speed;
    next.crop = this.crop;
    next.filter = this.filter;
    next.brightness = this.brightness;
    next.contrast = this.contrast;
    next.saturation = this.saturation;
    next.muted = this.muted;
    return next;
  }

  get clip(): Clip {
    return this.clips[this.selected];
  }

  offset(index: number): number {
    let sum = 0;
    for (let i = 0; i < index; i++) {
      sum += this.clips[i].length;
    }
    return sum;
  }

  get length(): number {
    return this.offset(this.clips.length);
  }

  get position(): number {
    return this.offset(this.selected) + this.cursor - this.clip.start;
  }

  get durationMs(): number {
    return Math.round(this.length / this.speed);
  }

  get positionMs(): number {
    return Math.round(this.position / this.speed);
  }

  seek(position: number): void {
    let remaining = Math.round(Math.max(0, Math.min(this.length, position)));
    this.selected = 0;
    while (remaining >= this.clip.length && this.selected + 1 < this.clips.length) {
      remaining -= this.clip.length;
      this.selected++;
    }
    this.cursor = this.clip.start + remaining;
  }

  select(index: number): void {
    this.selected = index;
    this.cursor = this.clip.start + Math.round(this.clip.length / 2);
  }

  get canSplit(): boolean {
    return this.cursor - this.clip.start >= MIN_CLIP_MS && this.clip.end - this.cursor >= MIN_CLIP_MS;
  }

  split(): void {
    if (!this.canSplit) {
      return;
    }
    this.clips.splice(this.selected, 1, new Clip(this.clip.start, this.cursor), new Clip(this.cursor, this.clip.end));
    this.selected++;
  }

  remove(): void {
    if (this.clips.length > 1) {
      this.clips.splice(this.selected, 1);
      this.select(Math.min(this.selected, this.clips.length - 1));
    }
  }

  limit(leading: boolean, delta: number): number {
    if (leading) {
      const lower = this.selected === 0 ? 0 : this.clips[this.selected - 1].end;
      return Math.min(this.clip.length - MIN_CLIP_MS, Math.max(lower - this.clip.start, delta));
    }
    const upper = this.selected === this.clips.length - 1 ? SOURCE_MS : this.clips[this.selected + 1].start;
    return Math.max(MIN_CLIP_MS - this.clip.length, Math.min(upper - this.clip.end, delta));
  }

  trim(leading: boolean, delta: number): void {
    const shift = this.limit(leading, Math.round(delta));
    this.clips[this.selected] = leading ? new Clip(this.clip.start + shift, this.clip.end) :
      new Clip(this.clip.start, this.clip.end + shift);
    this.cursor = Math.max(this.clip.start, Math.min(this.cursor, this.clip.end - 1));
  }
}
