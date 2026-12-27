import { FrameCallback, UIContext } from '@kit.ArkUI';
import { image } from '@kit.ImageKit';
import { fileIo as fs } from '@kit.CoreFileKit';
import { systemDateTime } from '@kit.BasicServicesKit';
import { DEBUG } from 'BuildProfile';

const REQUEST: string = '/SimHarborFrames.request';
const BUDGET: number = 60 * 1024 * 1024;

function now(): number {
  return systemDateTime.getUptime(systemDateTime.TimeType.ACTIVE, true) / 1e6;
}

class Metadata {
  id: string;
  width: number = 0;
  height: number = 0;
  format: string = '';
  times: number[] = [];
  latency: number[] = [];
  skipped: number = 0;
  error: string = '';
  constructor(id: string) { this.id = id; }
}

// Bounded, opt-in snapshots of the two cards in one ArkUI component.
// No clock, controller or position from the playback model supplies pixels.
export class FrameBurst extends FrameCallback {
  private meta: Metadata;
  private context: UIContext;
  private path: string;
  private buffers: ArrayBuffer[] = [];
  private started: number = -1;
  private layout: number = -1;
  private pending: number = 0;
  private cancelled: boolean = false;

  private constructor(context: UIContext, root: string, id: string) {
    super();
    this.context = context;
    this.meta = new Metadata(id);
    this.path = root + '/SimHarborFrames-' + id;
  }

  static open(context: UIContext, root: string): FrameBurst | undefined {
    if (!DEBUG) return undefined;
    const request = root + REQUEST;
    if (!fs.accessSync(request)) return undefined;
    const stat = fs.lstatSync(request);
    if (!stat.isFile() || stat.isSymbolicLink() || stat.size !== 32) throw new Error('Invalid capture request');
    const id = fs.readTextSync(request, { length: 32 });
    fs.unlinkSync(request);
    if (!/^[0-9a-f]{32}$/.test(id)) throw new Error('Invalid capture ID');
    const job = new FrameBurst(context, root, id);
    job.context.postFrameCallback(job);
    return job;
  }

  cancel(): void {
    this.cancelled = true;
    this.buffers = [];
  }

  onFrame(_ts: number): void {
    if (this.cancelled) return;
    const time = now();
    // Wait for the two-column scene to replace the original single card.
    // This uses part of the existing 200 ms pre-roll, before either side moves.
    if (this.layout < 0) this.layout = time;
    if (time - this.layout < 32) {
      this.context.postFrameCallback(this);
      return;
    }
    if (this.started < 0) this.started = time;
    if (time - this.started > 2100) {
      this.cancel();
      return;
    }
    if (time - this.started >= 1350 || this.meta.error.length > 0) {
      if (this.pending === 0) {
        this.save().catch(() => { this.cancel(); });
        return;
      }
    } else if (this.pending >= 2) {
      this.meta.skipped++;
    } else {
      this.pending++;
      this.sample(time).catch(() => {
        this.meta.error = 'snapshot';
      }).finally(() => { this.pending--; });
    }
    this.context.postFrameCallback(this);
  }

  onIdle(_remaining: number): void {}

  private async sample(time: number): Promise<void> {
    const map = await this.context.getComponentSnapshot().get('lab-scroll', { scale: 0.3 });
    try {
      if (this.cancelled) return;
      const info = map.getImageInfoSync();
      const w = info.size.width;
      const h = info.size.height;
      const format = info.pixelFormat === image.PixelMapFormat.RGBA_8888 ? 'rgba' :
        info.pixelFormat === image.PixelMapFormat.BGRA_8888 ? 'bgra' : '';
      if (this.buffers.length === 0) {
        this.meta.width = w;
        this.meta.height = h;
        this.meta.format = format;
      }
      const size = w * h * 4;
      const times = this.meta.times;
      if (times.length > 0 && times[times.length - 1] >= time - this.started) {
        this.meta.error = 'order';
        return;
      }
      if (!format || w < 160 || h < 160 || w > 1024 || h > 1024 ||
        this.meta.width !== w || this.meta.height !== h || this.meta.format !== format) {
        this.meta.error = 'geometry';
        return;
      }
      if (this.buffers.length >= 120 || (this.buffers.length + 1) * size > BUDGET) {
        this.meta.error = 'capacity';
        return;
      }
      const pixels = new ArrayBuffer(size);
      map.readPixelsToBufferSync(pixels);
      this.buffers.push(pixels);
      this.meta.times.push(time - this.started);
      this.meta.latency.push(now() - time);
    } finally {
      map.release().catch(() => {});
    }
  }

  private async save(): Promise<void> {
    if (!this.meta.error) {
      const file = fs.openSync(this.path + '.bin', fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
      try {
        for (const buf of this.buffers) {
          if (this.cancelled) return;
          if (await fs.write(file.fd, buf) !== buf.byteLength) throw new Error('Short frame write');
        }
      } finally {
        fs.closeSync(file);
      }
    }
    this.buffers = [];
    if (this.cancelled) return;
    const info = fs.openSync(this.path + '.json', fs.OpenMode.CREATE | fs.OpenMode.WRITE_ONLY | fs.OpenMode.TRUNC);
    try {
      const text = JSON.stringify(this.meta);
      if (fs.writeSync(info.fd, text) !== text.length) throw new Error('Short metadata write');
    } finally {
      fs.closeSync(info);
    }
  }
}
