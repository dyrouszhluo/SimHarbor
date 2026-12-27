import { common } from '@kit.AbilityKit';
import { systemDateTime } from '@kit.BasicServicesKit';
import { fileIo as fs } from '@kit.CoreFileKit';

const HEX = /^[0-9a-f]{32}$/;
const NAME = /^[A-Za-z][A-Za-z0-9_.-]{0,63}$/;
const MAX_BYTES = 2 * 1024 * 1024;
const MAX_SAMPLES = 2000;

/** Window center x/y, width, height in vp, effective opacity, rotation in degrees. */
export interface Observation {
  value: number[];
  goal?: number[];
}

export interface WatchHooks {
  defaults: string[];
  targets: Map<string, () => Observation | undefined>;
  prepare?: (targets: string[]) => void;
  animate?: (scene: string, targets: string[]) => boolean;
  finish?: () => void;
}

interface Request {
  token: string;
  recordingId: string;
  operation: string;
  durationMs?: number;
  targets?: string[];
  scene?: string;
}

interface Reply {
  token: string;
  recordingId: string;
  state: string;
  samples: number;
  error?: string;
}

interface Frame {
  t: number;
  nodes: Record<string, number[]>;
  goals: Record<string, number[]>;
}

interface Recording {
  version: number;
  recordingId: string;
  startEpochMs: number;
  reason: string;
  targets: string[];
  frames: Frame[];
}

function clock(): number {
  return systemDateTime.getUptime(systemDateTime.TimeType.ACTIVE, true) / 1e6;
}

function geometry(values: number[]): boolean {
  return values.length === 6 && values.every((n: number) => Number.isFinite(n) && Math.abs(n) <= 1e7)
    && values[2] >= 0 && values[3] >= 0 && values[4] >= 0 && values[4] <= 1;
}

// All fields are numeric or restricted to ASCII. Publish only fully written files.
async function publish(path: string, text: string): Promise<void> {
  const temp = path + '.tmp';
  const file = await fs.open(temp, fs.OpenMode.WRITE_ONLY | fs.OpenMode.CREATE | fs.OpenMode.TRUNC);
  try {
    const written = await fs.write(file.fd, text);
    if (written !== text.length) throw new Error('Incomplete watch output');
  } finally {
    await fs.close(file);
  }
  await fs.rename(temp, path);
}

/** One Debug page at a time. Call sample() after assigning all values in AnimatorResult.onFrame. */
export class AnimationWatch {
  private prefix: string;
  private hooks: WatchHooks;
  private pollTimer: number = -1;
  private endTimer: number = -1;
  private reading: boolean = false;
  private current?: Recording;
  private last?: Recording;
  private failed: boolean = false;
  private startTime: number = 0;
  private bytes: number = 0;
  private writing?: Promise<void>;

  static open(ctx: common.UIAbilityContext, hooks: WatchHooks): AnimationWatch | undefined {
    if (!ctx.applicationInfo.debug) return undefined;
    return new AnimationWatch(ctx.getApplicationContext().filesDir, hooks);
  }

  private constructor(directory: string, hooks: WatchHooks) {
    this.hooks = hooks;
    this.prefix = directory + '/simharbor-watch-';
    this.pollTimer = setInterval(() => { this.poll(); }, 150);
  }

  close(): void {
    clearInterval(this.pollTimer);
    this.pollTimer = -1;
    this.end('background');
  }

  sample(): void {
    const rec = this.current;
    if (!rec) return;
    const t = rec.frames.length === 0 ? 0 : clock() - this.startTime;
    const frame: Frame = { t, nodes: {}, goals: {} };
    for (const name of rec.targets) {
      const read = this.hooks.targets.get(name);
      if (!read) continue;
      try {
        const data = read();
        if (!data || !geometry(data.value)) continue;
        frame.nodes[name] = data.value.slice();
        if (data.goal && geometry(data.goal)) frame.goals[name] = data.goal.slice();
      } catch {
        // A detached component produces a gap, never an invented value.
      }
    }
    this.bytes += JSON.stringify(frame).length + 1;
    if (this.bytes > MAX_BYTES) {
      this.end('limit');
      return;
    }
    rec.frames.push(frame);
    if (rec.frames.length >= MAX_SAMPLES) this.end('limit');
  }

  private end(reason: string): void {
    const rec = this.current;
    if (!rec) return;
    this.current = undefined;
    this.last = rec;
    clearTimeout(this.endTimer);
    rec.reason = reason;
    this.writing = publish(this.prefix + rec.recordingId + '.json', JSON.stringify(rec))
      .catch(() => { this.failed = true; });
    this.hooks.finish?.();
  }

  private async start(req: Request): Promise<string> {
    if (this.current) return 'WATCH_ACTIVE';
    const names = req.targets ?? [];
    const targets = names.length === 0 ? this.hooks.defaults : names;
    const duration = req.durationMs ?? 15000;
    if (!Array.isArray(names) || !Number.isInteger(duration) || duration < 100 || duration > 15000 ||
      targets.length < 1 || targets.length > 8 || new Set<string>(targets).size !== targets.length ||
      !targets.every((name: string) => typeof name === 'string' && NAME.test(name))) return 'WATCH_QUERY_INVALID';
    if (!targets.every((name: string) => this.hooks.targets.has(name))) return 'WATCH_TARGET_NOT_FOUND';
    await this.writing;
    if (this.last?.recordingId === req.recordingId ||
      await fs.access(this.prefix + req.recordingId + '.json')) return 'WATCH_ID_REUSED';
    if (this.pollTimer < 0) return 'WATCH_UNAVAILABLE';
    this.hooks.prepare?.(targets.slice());
    this.failed = false;
    this.bytes = 1024;
    // Anchor trace zero to the device display sampler. Frame deltas stay monotonic.
    this.current = { version: 1, recordingId: req.recordingId, targets: targets.slice(), frames: [],
      reason: '', startEpochMs: Date.now() };
    this.startTime = clock();
    this.sample();
    this.endTimer = setTimeout(() => {
      this.sample();
      this.end('duration');
    }, duration);
    return '';
  }

  private async dispatch(req: Request): Promise<string> {
    if (req.operation === 'start') return this.start(req);
    const active = this.current?.recordingId === req.recordingId;
    if (!active && this.last?.recordingId !== req.recordingId) return 'WATCH_NOT_FOUND';
    if (req.operation === 'animate') {
      const scene = req.scene;
      if (!active || !this.current) return 'WATCH_NOT_FOUND';
      if (typeof scene !== 'string' || !NAME.test(scene) ||
        !this.hooks.animate?.(scene, this.current.targets.slice())) return 'WATCH_SCENE_UNAVAILABLE';
    } else if (req.operation === 'stop') {
      if (active) {
        this.sample();
        this.end('stopped');
      }
      await this.writing;
    } else if (req.operation !== 'status') {
      return 'WATCH_QUERY_INVALID';
    }
    return this.failed ? 'WATCH_IO' : '';
  }

  private async poll(): Promise<void> {
    if (this.reading || this.pollTimer < 0) return;
    this.reading = true;
    try {
      const path = this.prefix + 'request.json';
      if (!await fs.access(path)) return;
      const stat = await fs.lstat(path);
      if (!stat.isFile() || stat.size <= 0 || stat.size > 8192) return;
      const req = JSON.parse(await fs.readText(path, { length: stat.size })) as Request;
      if (typeof req.token !== 'string' || !HEX.test(req.token) ||
        typeof req.recordingId !== 'string' || !HEX.test(req.recordingId)) return;
      await fs.unlink(path);
      if (this.pollTimer < 0) return;
      const reply: Reply = { token: req.token, recordingId: req.recordingId, state: 'error', samples: 0 };
      try {
        const error = await this.dispatch(req);
        const active = this.current?.recordingId === req.recordingId;
        const rec = active ? this.current : this.last;
        if (error || !rec) {
          reply.error = error || 'WATCH_NOT_FOUND';
        } else {
          reply.state = active ? 'recording' : 'finished';
          reply.samples = rec.frames.length;
        }
      } catch {
        reply.error = 'WATCH_UNAVAILABLE';
      }
      await publish(this.prefix + 'response.json', JSON.stringify(reply));
    } catch {
      // Requests may still be in transit or removed after a timeout. Never retry a consumed command.
    } finally {
      this.reading = false;
    }
  }
}
