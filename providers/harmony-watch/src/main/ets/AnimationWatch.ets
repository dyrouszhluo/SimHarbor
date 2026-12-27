import { common } from '@kit.AbilityKit';
import { systemDateTime } from '@kit.BasicServicesKit';
import { fileIo as fs } from '@kit.CoreFileKit';
import { FrameCallback, UIContext, window } from '@kit.ArkUI';
import { Header, Observation, Sample, validRegion } from './Trace';
import { Recorder } from './Recorder';
import { save } from './Save';

const HEX = /^[0-9a-f]{32}$/;
const NAME = /^[A-Za-z][A-Za-z0-9_.-]{0,63}$/;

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
  region?: number[];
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

function clock(): number {
  return systemDateTime.getUptime(systemDateTime.TimeType.ACTIVE, true) / 1e6;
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

class Refresh extends FrameCallback {
  private tick: (ts: number) => void;

  constructor(tick: (ts: number) => void) {
    super();
    this.tick = tick;
  }

  onFrame(ts: number): void { this.tick(ts); }
  onIdle(_remaining: number): void {}
}

/** One Debug page at a time. The observer owns the refresh subscription. */
export class AnimationWatch {
  private prefix: string;
  private hooks: WatchHooks;
  private pollTimer: number = -1;
  private endTimer: number = -1;
  // The private request/response files outlive individual ArkUI pages. Only
  // one poll may own them, including during handoff to a newly shown page.
  private static owner?: AnimationWatch;
  private static reading: boolean = false;
  private static last?: Recorder;
  private current?: Recorder;
  private ctx: common.UIAbilityContext;

  static open(ctx: common.UIAbilityContext, hooks: WatchHooks): AnimationWatch | undefined {
    if (!ctx.applicationInfo.debug) return undefined;
    AnimationWatch.owner?.close();
    const page = new AnimationWatch(ctx, hooks);
    AnimationWatch.owner = page;
    return page;
  }

  private constructor(ctx: common.UIAbilityContext, hooks: WatchHooks) {
    this.ctx = ctx;
    this.hooks = hooks;
    this.prefix = ctx.getApplicationContext().filesDir + '/simharbor-watch-';
    this.pollTimer = setInterval(() => { this.poll(); }, 150);
  }

  close(): void {
    if (AnimationWatch.owner !== this) return;
    AnimationWatch.owner = undefined;
    clearInterval(this.pollTimer);
    this.pollTimer = -1;
    this.current?.end('background');
  }

  private capture(rec: Recorder, ui: UIContext, win: window.Window, t: number): void {
    const rect = win.getWindowProperties().windowRect;
    const sample: Sample = { t, width: ui.px2vp(rect.width), height: ui.px2vp(rect.height), observations: [] };
    for (const name of rec.header.targets) {
      let observation: Observation = { value: [] };
      try {
        const read = this.hooks.targets.get(name);
        const data = read?.();
        if (data && data.visible !== false && data.value.length === 6) {
          observation.value = data.value.slice();
          if (data.goal?.length === 6) observation.goal = data.goal.slice();
        }
      } catch {
        // Detached nodes are absent until the registered reader returns a value again.
      }
      sample.observations.push(observation);
    }
    rec.push(sample);
  }

  private async start(req: Request): Promise<string> {
    if (this.current) return 'WATCH_ACTIVE';
    const names = req.targets ?? [];
    const targets = names.length === 0 ? this.hooks.defaults : names;
    const duration = req.durationMs ?? 15000;
    if ((req.region !== undefined && !validRegion(req.region)) || !Array.isArray(names) ||
      !Number.isInteger(duration) || duration < 100 || duration > 15000 ||
      targets.length < 1 || targets.length > 8 || new Set<string>(targets).size !== targets.length ||
      !targets.every((name: string) => typeof name === 'string' && NAME.test(name))) return 'WATCH_QUERY_INVALID';
    if (!targets.every((name: string) => this.hooks.targets.has(name))) return 'WATCH_TARGET_NOT_FOUND';
    await AnimationWatch.last?.writing;
    if (AnimationWatch.last?.header.recordingId === req.recordingId ||
      await fs.access(this.prefix + req.recordingId + '.json')) return 'WATCH_ID_REUSED';
    const win = await window.getLastWindow(this.ctx);
    const ui = win.getUIContext();
    if (AnimationWatch.owner !== this) return 'WATCH_UNAVAILABLE';
    this.hooks.prepare?.(targets.slice());
    const header: Header = { version: 2, recordingId: req.recordingId, targets: targets.slice(),
      region: req.region, startEpochMs: Date.now() };
    const startTime = clock();
    const rec = new Recorder(this.prefix + req.recordingId + '.json', header, save, () => {
      AnimationWatch.last = this.current;
      this.current = undefined;
      clearTimeout(this.endTimer);
      this.hooks.finish?.();
    });
    this.current = rec;
    const refresh = new Refresh((ts: number) => {
      if (this.current !== rec) return;
      try {
        const elapsed = clock() - startTime;
        if (rec.acceptRefresh(ts, elapsed, duration)) this.capture(rec, ui, win, rec.frameTimeMs());
        if (this.current === rec) ui.postFrameCallback(refresh);
      } catch {
        rec.end('background');
      }
    });
    try {
      this.capture(rec, ui, win, 0);
      ui.postFrameCallback(refresh);
      this.endTimer = setTimeout(() => { rec.end('duration'); }, duration);
    } catch {
      rec.end('background');
      return 'WATCH_UNAVAILABLE';
    }
    return '';
  }

  private async dispatch(req: Request): Promise<string> {
    if (req.operation === 'start') return this.start(req);
    const active = this.current?.header.recordingId === req.recordingId;
    if (!active && AnimationWatch.last?.header.recordingId !== req.recordingId) return 'WATCH_NOT_FOUND';
    if (req.operation === 'animate') {
      const scene = req.scene;
      if (!active || !this.current) return 'WATCH_NOT_FOUND';
      if (typeof scene !== 'string' || !NAME.test(scene) ||
        !this.hooks.animate?.(scene, this.current.header.targets.slice())) return 'WATCH_SCENE_UNAVAILABLE';
    } else if (req.operation === 'stop') {
      if (active) this.current?.end('stopped');
    } else if (req.operation !== 'status') {
      return 'WATCH_QUERY_INVALID';
    }
    if (AnimationWatch.last?.header.recordingId === req.recordingId) {
      await AnimationWatch.last.writing;
      if (AnimationWatch.last.failed) return 'WATCH_IO';
    }
    return '';
  }

  private async poll(): Promise<void> {
    if (AnimationWatch.reading || AnimationWatch.owner !== this) return;
    AnimationWatch.reading = true;
    try {
      const path = this.prefix + 'request.json';
      if (!await fs.access(path)) return;
      const stat = await fs.lstat(path);
      if (!stat.isFile() || stat.size <= 0 || stat.size > 8192) return;
      const req = JSON.parse(await fs.readText(path, { length: stat.size })) as Request;
      if (typeof req.token !== 'string' || !HEX.test(req.token) ||
        typeof req.recordingId !== 'string' || !HEX.test(req.recordingId)) return;
      // Before consumption, leave the request for the next page. Once
      // consumed, always answer its token, even if the page closed mid-I/O.
      if (AnimationWatch.owner !== this) return;
      await fs.unlink(path);
      const reply: Reply = { token: req.token, recordingId: req.recordingId, state: 'error', samples: 0 };
      try {
        const canAnswer = AnimationWatch.owner === this || req.operation === 'stop' || req.operation === 'status';
        const error = canAnswer ? await this.dispatch(req) : 'WATCH_UNAVAILABLE';
        const active = this.current?.header.recordingId === req.recordingId;
        const rec = active ? this.current : AnimationWatch.last;
        if (error || !rec) {
          reply.error = error || 'WATCH_NOT_FOUND';
        } else {
          reply.state = active ? 'recording' : 'finished';
          reply.samples = rec.samples;
        }
      } catch {
        reply.error = 'WATCH_UNAVAILABLE';
      }
      await publish(this.prefix + 'response.json', JSON.stringify(reply));
    } catch {
      // Requests may still be in transit or removed after a timeout. Never retry a consumed command.
    } finally {
      AnimationWatch.reading = false;
    }
  }
}
