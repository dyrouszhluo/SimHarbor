import type { Cursor, Header, Sample } from './Trace';

type SaveBatch = (path: string, header: Header, cursor: Cursor, samples: Sample[], reason: string) => Promise<Cursor>;

// Only one batch may be in taskpool. A slow filesystem can fill the waiting
// queue once, then we finish the accepted prefix instead of dropping frames.
export class Recorder {
  header: Header;
  samples: number = 0;
  failed: boolean = false;
  writing?: Promise<void>;
  private path: string;
  private save: SaveBatch;
  private stopped?: () => void;
  private reason: string = '';
  private busy: boolean = false;
  private lastRefresh: number = -1;
  private firstRefresh: number = -1;
  private offset: number = 0;
  private pending: Sample[] = [];
  private cursor: Cursor = { bytes: 0, count: 0, previous: [], reason: '' };

  constructor(path: string, header: Header, save: SaveBatch, stopped: () => void) {
    this.path = path;
    this.header = header;
    this.save = save;
    this.stopped = stopped;
  }

  // Anchor the first frame on active uptime, then use ArkUI's frame deltas.
  // The callback can sit in a busy queue without changing the animation clock.
  acceptRefresh(ts: number, elapsed: number, duration: number): boolean {
    if (this.reason) return false;
    if (elapsed >= duration) {
      this.end('duration');
      return false;
    }
    if (!Number.isFinite(ts) || ts < 0 || ts <= this.lastRefresh) return false;
    if (this.firstRefresh < 0) {
      this.firstRefresh = ts;
      this.offset = elapsed;
    }
    this.lastRefresh = ts;
    if (this.frameTimeMs() >= duration) {
      this.end('duration');
      return false;
    }
    return true;
  }

  frameTimeMs(): number {
    return this.offset + (this.lastRefresh - this.firstRefresh) / 1e6;
  }

  push(sample: Sample): void {
    if (this.reason) return;
    this.pending.push(sample);
    this.samples++;
    if (this.samples === 2000 || this.pending.length === 64) this.end('limit');
    else if (this.pending.length >= 8) this.flush();
  }

  end(reason: string): void {
    if (this.reason) return;
    this.reason = reason;
    this.flush();
    // The last writer is retained across page changes, but its UI hooks are not.
    const stopped = this.stopped;
    this.stopped = undefined;
    stopped?.();
  }

  private flush(): void {
    if (!this.busy) this.writing = this.drain();
  }

  private async drain(): Promise<void> {
    this.busy = true;
    try {
      while (!this.cursor.reason && (this.reason || this.pending.length >= 8)) {
        const batch = this.pending.splice(0, 8);
        const finalReason = this.pending.length === 0 ? this.reason : '';
        this.cursor = await this.save(this.path, this.header, this.cursor, batch, finalReason);
      }
      if (this.cursor.reason) {
        this.samples = this.cursor.count;
        this.pending = [];
        this.end(this.cursor.reason);
      }
    } catch {
      this.failed = true;
      this.pending = [];
      this.end('error');
    } finally {
      this.busy = false;
    }
  }
}
