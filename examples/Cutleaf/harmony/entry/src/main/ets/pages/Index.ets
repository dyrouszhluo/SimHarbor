import { common } from '@kit.AbilityKit';
import { fileIo as fs } from '@kit.CoreFileKit';
import { image } from '@kit.ImageKit';
import { media } from '@kit.MediaKit';
import { Project, Clip, timecode } from '../editor/Project';
import { publish } from '../editor/DebugState';
import { render, ExportPlan, Segment } from '../media/Export';
import { StillPreview } from '../media/Still';
import { filmstrip, stageSource, SPEEDS, Speed } from '../media/Preview';

const INK = '#101214';
const PANEL = '#1C1F22';
const RAISED = '#292D31';
const LIME = '#D6FB62';
const WHITE = '#F6F7F8';
const MIST = '#A5AAB3';

const LIME_TINT = new ColorFilter([0.84, 0, 0, 0, 0, 0, 0.98, 0, 0, 0, 0, 0, 0.38, 0, 0, 0, 0, 0, 1, 0]);
const WHITE_TINT = new ColorFilter([1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0]);
// Grade the decoded pixels before ArkUI applies opacity to unselected clips.
// A node saturation effect alone leaks color through a dimmed parent Row.
const MONO_TINT = new ColorFilter([
  0.2126, 0.7152, 0.0722, 0, 0,
  0.2126, 0.7152, 0.0722, 0, 0,
  0.2126, 0.7152, 0.0722, 0, 0,
  0, 0, 0, 1, 0
]);

interface Crop {
  id: string;
  label: string;
  ratio: number;
}

const CROPS: Crop[] = [
  { id: 'crop_wide', label: '16:9', ratio: 16 / 9 },
  { id: 'crop_square', label: '1:1', ratio: 1 },
  { id: 'crop_portrait', label: '9:16', ratio: 9 / 16 },
  { id: 'crop_classic', label: '4:3', ratio: 4 / 3 },
  { id: 'crop_feed', label: '4:5', ratio: 4 / 5 }
];

const FILTERS: string[] = ['Original', 'Mono', 'Vivid', 'Amber', 'Fade'];

function saturation(filter: string, amount: number): number {
  const base = filter === 'Vivid' ? 1.55 : filter === 'Amber' ? 0.55 : filter === 'Fade' ? 0.7 : 1;
  return filter === 'Mono' ? 0 : base * (1 + amount / 100);
}

function contrast(filter: string, amount: number): number {
  const base = filter === 'Mono' ? 1.22 : filter === 'Vivid' ? 1.1 : filter === 'Fade' ? 0.78 : 1;
  return base * (1 + amount / 125);
}

// Mono thumbnails already use a grayscale pixel matrix. Preserve their neutral contrast.
function imageContrast(filter: string, amount: number): number {
  return filter === 'Mono' ? 1 + amount / 125 : contrast(filter, amount);
}

function imageTint(filter: string, amount: number): ColorFilter {
  if (filter === 'Mono') {
    return MONO_TINT;
  }
  if (filter === 'Original' && amount === 0) {
    return WHITE_TINT;
  }
  const s = saturation(filter, amount);
  const tint = filter === 'Amber' ? 0.3 : 0;
  const r = 0.2126 * (1 - s);
  const g = 0.7152 * (1 - s);
  const b = 0.0722 * (1 - s);
  return new ColorFilter([
    (r + s) * (1 + tint), g * (1 + tint), b * (1 + tint), 0, 0,
    r, g + s, b, 0, 0,
    r * (1 - tint), g * (1 - tint), (b + s) * (1 - tint), 0, 0,
    0, 0, 0, 1, 0
  ]);
}

@Entry
@Component
struct Index {
  private context: common.UIAbilityContext = this.getUIContext().getHostContext() as common.UIAbilityContext;
  @State private project: Project = new Project();
  @State private past: Project[] = [];
  @State private future: Project[] = [];
  @State private tool: string = 'trim';
  @State private adjustment: string = 'Brightness';
  @State private widthVp: number = 390;
  @State private heightVp: number = 780;
  @State private trackWidth: number = 330;
  @State private expanded: boolean = false;
  @State private frames: image.PixelMap[] = [];
  @State private ready: boolean = false;
  @State private playing: boolean = false;
  @State private sourceError: string = '';
  @State private screen: string = 'editor';
  @State private previewPlaying: boolean = false;
  @State private previewReady: boolean = false;
  @State private previewPosition: number = 0;
  @State private previewDuration: number = 0;
  @State private errorMessage: string = '';
  @State private errorTitle: string = '';
  private surface: XComponentController = new XComponentController();
  private player?: media.AVPlayer;
  private source?: fs.File;
  private exported?: fs.File;
  private previewSurface: XComponentController = new XComponentController();
  private preview?: media.AVPlayer;
  private previewTimer: number = -1;
  private exports: number = 0;
  private seq: number = 0;
  private lastSample: number = 0;
  private disposed: boolean = false;
  private playRequested: boolean = false;
  private loadingTimer: number = -1;
  private scrubStart: number = 0;
  private scrubbing: boolean = false;
  private hidden: boolean = false;
  private stillPreview?: StillPreview;
  @State private still: image.PixelMap | undefined = undefined;

  private refreshStill(): void {
    const idle = this.ready && !this.playing && !this.playRequested && !this.scrubbing &&
      !this.hidden && !this.disposed && this.screen === 'editor';
    this.stillPreview?.update(idle ? this.project : undefined);
  }

  private showStill(frame: image.PixelMap | undefined): void {
    const previous = this.still;
    this.still = frame;
    if (previous) {
      previous.release().catch(() => console.warn('Cutleaf: still release failed'));
    }
  }

  private finishScrub(): void {
    this.scrubbing = false;
    this.refreshStill();
  }

  private record(sample: boolean = false): void {
    const now = Date.now();
    if (this.disposed || (sample && now - this.lastSample < 200)) {
      return;
    }
    this.lastSample = now;
    publish(this.context.filesDir, {
      seq: ++this.seq, durationMs: this.project.durationMs, positionMs: this.project.positionMs,
      speedPercent: Math.round(this.project.speed * 100), parts: this.project.clips.length,
      selected: this.project.selected, square: this.project.crop === '1:1', mono: this.project.filter === 'Mono',
      cropRatioMilli: Math.round(1000 * this.ratio()),
      filter: this.project.filter, contrast: this.project.contrast, saturation: this.project.saturation,
      brightness: this.project.brightness, muted: this.project.muted, playing: this.playing, ready: this.ready,
      exports: this.exports, screen: this.screen, tool: this.tool,
      previewPlaying: this.previewPlaying, previewReady: this.previewReady, previewPositionMs: this.previewPosition
    });
  }

  aboutToAppear(): void {
    this.record();
  }

  onPageShow(): void {
    this.hidden = false;
    this.refreshStill();
  }

  onPageHide(): void {
    this.hidden = true;
    this.pause();
    this.finishScrub();
    if (this.previewPlaying) {
      this.togglePreview();
    }
  }

  onBackPress(): boolean {
    if (this.screen !== 'editor') {
      this.closeExport();
      return true;
    }
    if (this.expanded) {
      this.expanded = false;
      this.record();
      return true;
    }
    return false;
  }

  aboutToDisappear(): void {
    this.disposed = true;
    this.releaseSource();
    this.closeExport();
    this.frames.forEach((frame: image.PixelMap) => frame.release());
  }

  private async releaseSource(): Promise<void> {
    clearTimeout(this.loadingTimer);
    this.stillPreview?.dispose();
    this.stillPreview = undefined;
    this.showStill(undefined);
    const player = this.player;
    const source = this.source;
    this.player = undefined;
    this.source = undefined;
    await this.releaseMedia(player, source);
  }

  private async releaseMedia(player: media.AVPlayer | undefined, source: fs.File | undefined): Promise<void> {
    try {
      try {
        await player?.release();
      } finally {
        if (source) {
          await fs.close(source);
        }
      }
    } catch {
      console.warn('Cutleaf: preview cleanup failed');
    }
  }

  private playbackFailed(reason: string): void {
    if (this.disposed) {
      return;
    }
    clearTimeout(this.loadingTimer);
    this.playRequested = false;
    this.playing = false;
    this.ready = false;
    this.sourceError = reason;
    this.releaseSource();
    this.record();
  }

  private async loadSource(): Promise<void> {
    this.sourceError = '';
    this.ready = false;
    this.record();
    try {
      await this.releaseSource();
      const path = await stageSource(this.context);
      if (this.disposed) {
        return;
      }
      const player = await media.createAVPlayer();
      if (this.disposed) {
        await player.release();
        return;
      }
      this.stillPreview = new StillPreview(path, (frame: image.PixelMap | undefined) => this.showStill(frame));
      this.player = player;
      player.on('error', (error) => {
        if (this.player === player) {
          this.playbackFailed('Cannot play Coast.mp4 (' + error.code + ').');
        }
      });
      player.on('stateChange', (state: media.AVPlayerState) => {
        if (this.player !== player) {
          return;
        }
        if (state === 'initialized') {
          player.surfaceId = this.surface.getXComponentSurfaceId();
          player.prepare().catch(() => {
            if (this.player === player) {
              this.playbackFailed('Cannot prepare Coast.mp4.');
            }
          });
        } else if (state === 'prepared') {
          this.syncPlayer();
        } else if (state === 'playing' || state === 'paused' || state === 'completed') {
          if (state === 'playing' && !this.playRequested) {
            this.pause();
            return;
          }
          this.playing = state === 'playing';
          this.playRequested = false;
          if (state === 'completed') {
            this.project.seek(this.project.length);
          }
          this.refreshStill();
          this.record();
        }
      });
      player.on('seekDone', () => {
        if (!this.ready && this.player === player) {
          clearTimeout(this.loadingTimer);
          this.ready = true;
          this.refreshStill();
          this.record();
        }
      });
      player.on('timeUpdate', (ms: number) => {
        if (this.player === player) {
          this.advance(ms);
        }
      });
      this.loadingTimer = setTimeout(() => {
        if (this.player === player && !this.ready) {
          this.playbackFailed('Opening Coast.mp4 took too long.');
        }
      }, 15000);
      this.source = fs.openSync(path, fs.OpenMode.READ_ONLY);
      player.fdSrc = { fd: this.source.fd };
      if (this.frames.length === 0) {
        filmstrip(path, (frame: image.PixelMap) => {
          if (!this.disposed) {
            this.frames.push(frame);
          }
          return !this.disposed;
        }).catch(() => console.warn('Cutleaf: thumbnails unavailable'));
      }
    } catch {
      this.playbackFailed('Cannot open Coast.mp4.');
    }
  }

  private syncPlayer(previous?: Project): void {
    const player = this.player;
    if (!player || !['prepared', 'playing', 'paused', 'completed'].includes(player.state)) {
      return;
    }
    const speed = SPEEDS.find((value: Speed) => value.rate === this.project.speed);
    if (speed && previous?.speed !== this.project.speed) {
      player.setSpeed(speed.playback);
    }
    if (previous?.muted !== this.project.muted) {
      player.setVolume(this.project.muted ? 0 : 1);
    }
    if (previous?.cursor !== this.project.cursor) {
      player.seek(Math.min(this.project.cursor, this.project.clip.end - 1), media.SeekMode.SEEK_CLOSEST);
    }
  }

  private pause(): void {
    this.playRequested = false;
    const player = this.player;
    if (player?.state === 'playing') {
      player.pause().catch(() => {
        if (this.player === player) {
          this.playbackFailed('Cannot pause Coast.mp4.');
        }
      });
    }
    this.playing = false;
  }

  private toggle(): void {
    if (this.playing || this.playRequested) {
      this.pause();
      this.refreshStill();
      this.record();
    } else if (this.ready && this.player) {
      if (this.project.position >= this.project.length - 33) {
        this.seek(0);
      }
      const player = this.player;
      this.playRequested = true;
      this.refreshStill();
      player.play().catch(() => {
        if (this.player === player) {
          this.playbackFailed('Cannot start playback.');
        }
      });
    }
  }

  private advance(ms: number): void {
    if (!this.playing || ms < this.project.clip.start) {
      return;
    }
    const edit = this.project;
    while (ms >= edit.clip.end) {
      if (edit.selected === edit.clips.length - 1) {
        this.pause();
        edit.cursor = edit.clip.end;
        this.refreshStill();
        this.record();
        return;
      }
      const previousEnd = edit.clip.end;
      edit.selected++;
      if (edit.clip.start !== previousEnd) {
        edit.cursor = edit.clip.start;
        this.player?.seek(edit.cursor, media.SeekMode.SEEK_CLOSEST);
        this.record();
        return;
      }
    }
    edit.cursor = ms;
    this.record(true);
  }

  private seek(position: number): void {
    this.pause();
    this.project.seek(position);
    this.refreshStill();
    if (this.ready) {
      this.player?.seek(Math.min(this.project.cursor, this.project.clip.end - 1), media.SeekMode.SEEK_CLOSEST);
    }
    this.record();
  }

  private commit(update: (next: Project) => void): void {
    const next = this.project.copy();
    update(next);
    this.past.push(this.project);
    if (this.past.length > 60) {
      this.past.shift();
    }
    this.future = [];
    this.apply(next);
  }

  private apply(next: Project): void {
    this.pause();
    const previous = this.project;
    this.project = next;
    this.syncPlayer(previous);
    this.refreshStill();
    this.record();
  }

  private restore(undo: boolean): void {
    const from = undo ? this.past : this.future;
    const to = undo ? this.future : this.past;
    const previous = from.pop();
    if (previous) {
      to.push(this.project);
      this.apply(previous);
    }
  }

  private chooseTool(name: string): void {
    if (name === 'split') {
      if (this.project.canSplit) {
        this.commit((next: Project) => next.split());
      }
      return;
    }
    this.tool = name;
    this.record();
  }

  private trim(leading: boolean, amount: number): void {
    if (this.project.limit(leading, amount) !== 0) {
      this.commit((next: Project) => next.trim(leading, amount));
    }
  }

  private amount(): number {
    if (this.adjustment === 'Contrast') {
      return this.project.contrast;
    }
    return this.adjustment === 'Saturation' ? this.project.saturation : this.project.brightness;
  }

  private adjust(value: number): void {
    const amount = Math.max(-100, Math.min(100, Math.round(value / 10) * 10));
    if (amount === this.amount()) {
      return;
    }
    this.commit((next: Project) => {
      if (this.adjustment === 'Contrast') {
        next.contrast = amount;
      } else if (this.adjustment === 'Saturation') {
        next.saturation = amount;
      } else {
        next.brightness = amount;
      }
    });
  }

  private async exportMovie(): Promise<void> {
    if (this.screen !== 'editor') {
      return;
    }
    this.pause();
    this.screen = 'export';
    this.refreshStill();
    this.record();
    const plan: ExportPlan = {
      clips: this.project.clips.map((clip: Clip): Segment => {
        return { start: clip.start / 1000, end: clip.end / 1000, speed: this.project.speed };
      }),
      crop: this.project.crop, filter: this.project.filter, brightness: this.project.brightness / 100,
      muted: this.project.muted, contrast: this.project.contrast / 100, saturation: this.project.saturation / 100
    };
    let output: string;
    try {
      output = await render(this.context, plan);
    } catch (error) {
      if (!this.disposed) {
        const reason = (error as Error).message;
        this.errorTitle = 'Export failed';
        this.errorMessage = 'Could not create Cutleaf.mp4. ' +
          (reason ? reason.slice(0, 160) : 'Check available storage and try again.');
        this.screen = 'error';
        this.record();
      }
      return;
    }
    if (this.disposed) {
      return;
    }
    this.exports++;
    try {
      this.exported = fs.openSync(output, fs.OpenMode.READ_ONLY);
      this.screen = 'preview';
      this.previewTimer = setTimeout(() => this.previewFailed('Opening the video took too long.'), 15000);
      this.record();
    } catch {
      this.previewFailed('Could not open the saved file.');
    }
  }

  // Keep the descriptor for this particular export alive until AVPlayer releases it.
  private async loadPreview(): Promise<void> {
    const file = this.exported;
    if (!file || this.preview) {
      return;
    }
    const fail = (reason: string): void => {
      if (this.exported === file) {
        this.previewFailed(reason);
      }
    };
    try {
      const player = await media.createAVPlayer();
      if (this.exported !== file || this.preview) {
        await player.release();
        return;
      }
      this.preview = player;
      player.on('error', (error) => fail('Playback error ' + error.code + '.'));
      player.on('stateChange', (state: media.AVPlayerState) => {
        if (this.preview !== player) {
          return;
        }
        if (state === 'initialized') {
          player.surfaceId = this.previewSurface.getXComponentSurfaceId();
          player.prepare().catch(() => fail('Could not prepare the video.'));
        } else if (state === 'prepared') {
          this.previewDuration = player.duration;
          player.seek(1, media.SeekMode.SEEK_CLOSEST);
        } else if (state === 'playing' || state === 'paused' || state === 'completed') {
          this.previewPlaying = state === 'playing';
          if (state === 'completed') {
            this.previewPosition = this.previewDuration;
          }
          this.record();
        }
      });
      player.on('seekDone', (ms: number) => {
        if (this.preview === player) {
          clearTimeout(this.previewTimer);
          this.previewReady = true;
          this.previewPosition = Math.max(0, ms);
          this.record();
        }
      });
      player.on('timeUpdate', (ms: number) => {
        if (this.preview === player && ms >= 0) {
          this.previewPosition = ms;
          this.record(true);
        }
      });
      player.fdSrc = { fd: file.fd };
    } catch {
      fail('Could not open the player.');
    }
  }

  private async togglePreview(): Promise<void> {
    const player = this.preview;
    if (!player || !this.previewReady) {
      return;
    }
    try {
      if (player.state === 'playing') {
        await player.pause();
      } else {
        if (player.state === 'completed') {
          player.seek(0, media.SeekMode.SEEK_CLOSEST);
        }
        await player.play();
      }
    } catch {
      if (this.preview === player) {
        this.previewFailed('Could not change playback state.');
      }
    }
  }

  private releasePreview(): void {
    clearTimeout(this.previewTimer);
    this.releaseMedia(this.preview, this.exported);
    this.preview = undefined;
    this.exported = undefined;
    this.previewPlaying = false;
    this.previewReady = false;
    this.previewPosition = 0;
    this.previewDuration = 0;
  }

  private previewFailed(reason: string): void {
    this.releasePreview();
    this.errorTitle = 'Preview failed';
    this.errorMessage = 'Cutleaf.mp4 was saved. ' + reason;
    this.screen = 'error';
    this.record();
  }

  private closeExport(): void {
    if (this.screen === 'export' || this.screen === 'editor') {
      return;
    }
    this.screen = 'editor';
    this.refreshStill();
    this.releasePreview();
    this.record();
  }

  private exportWidth(): number {
    return Math.min(this.widthVp - 44, Math.max(48, this.heightVp - 218) * this.ratio());
  }

  private panelWidth(): number {
    return Math.min(this.widthVp - 28, 720);
  }

  private previewHeight(): number {
    return Math.min(this.panelWidth() * 9 / 16, Math.max(132, this.heightVp - 466));
  }

  private ratio(): number {
    return CROPS.find((crop: Crop) => crop.label === this.project.crop)?.ratio ?? 16 / 9;
  }

  private imageHeight(): number {
    return this.expanded ? Math.min(this.heightVp - 76, this.widthVp / this.ratio()) : this.previewHeight();
  }

  private stripHeight(): number {
    return Math.min(98, Math.max(58, (this.heightVp - this.previewHeight()) * 0.16));
  }

  // Read dynamic values inside each @Builder. ArkUI captures primitive arguments at first render.
  @Builder
  private icon(id: string, label: () => string, image: () => Resource, enabled: () => boolean, action: () => void) {
    Button({ type: ButtonType.Circle }) {
      Image(image()).width(21).height(21)
    }
    .id(id).accessibilityText(label()).width(40).height(40).backgroundColor(Color.Transparent)
    .enabled(enabled()).opacity(enabled() ? 1 : 0.35).onClick(action)
  }

  @Builder
  private header() {
    Row() {
      Image($r('app.media.leaf')).width(26).height(26)
      Text('Cutleaf').fontSize(23).fontWeight(FontWeight.Bold).letterSpacing(-0.9)
        .fontColor(WHITE).margin({ left: 6 })
      Blank()
      this.icon('edit_undo', () => 'Undo', () => $r('app.media.undo'), () => this.past.length > 0,
        () => this.restore(true))
      this.icon('edit_redo', () => 'Redo', () => $r('app.media.redo'), () => this.future.length > 0,
        () => this.restore(false))
      Button({ type: ButtonType.Normal }) {
        Row({ space: 6 }) {
          Text('Export').fontSize(14).fontWeight(FontWeight.Bold).fontColor(INK)
          Image($r('app.media.upload')).width(16).height(16)
        }
      }
      .id('edit_export').accessibilityText('Export').height(36).width(92).borderRadius(13)
      .margin({ left: 8 }).backgroundColor(LIME).onClick(() => this.exportMovie())
    }
    .width(this.panelWidth()).height(62)
  }

  @Builder
  private monitor() {
    Stack() {
      Stack() {
        XComponent({ id: 'coast', type: XComponentType.TEXTURE, controller: this.surface })
          .width(this.imageHeight() * 16 / 9).height(this.imageHeight())
          .invert(this.project.brightness < 0 ? 1 : 0)
          .onLoad(() => this.loadSource())
        if (this.project.brightness !== 0) {
          Row().width('100%').height('100%').backgroundColor(Color.White)
            .opacity(Math.abs(this.project.brightness) / 250).blendMode(BlendMode.PLUS)
        }
      }
      .width(this.imageHeight() * this.ratio()).height(this.imageHeight())
      .clip(true).blendMode(BlendMode.SRC_OVER, BlendApplyType.OFFSCREEN)
      .grayscale(this.project.filter === 'Mono' ? 1 : 0)
      .saturate(this.project.filter === 'Mono' ? 1 : saturation(this.project.filter, this.project.saturation))
      .contrast(contrast(this.project.filter, this.project.contrast))
      .invert(this.project.brightness < 0 ? 1 : 0)
      .sepia(this.project.filter === 'Amber' ? 0.65 : 0)
      if (this.still && !this.playing) {
        Image(this.still).id('player_graded_still').accessibilityText('Graded paused frame')
          .width(this.imageHeight() * this.ratio()).height(this.imageHeight())
          .objectFit(ImageFit.Cover).clip(true).hitTestBehavior(HitTestMode.None)
      }
      if (this.sourceError !== '') {
        Column({ space: 10 }) {
          Text(this.sourceError).id('player_error').fontColor(WHITE).fontSize(14)
          Button('Retry preview').id('player_retry').backgroundColor(RAISED).onClick(() => this.loadSource())
        }
      } else if (!this.ready) {
        LoadingProgress().color(LIME).width(32).height(32)
      }
    }
    .id('player_monitor').backgroundColor(Color.Black).clip(true).borderRadius(this.expanded ? 0 : 12)
    .width(this.expanded ? this.widthVp : this.panelWidth())
    .height(this.expanded ? this.heightVp - 64 : this.previewHeight())
  }

  @Builder
  private playButton(id: string, playing: () => boolean, ready: () => boolean, action: () => void) {
    Button({ type: ButtonType.Circle }) {
      Image(playing() ? $r('app.media.pause') : $r('app.media.play')).width(22).height(22)
    }
    .id(id).accessibilityText(playing() ? 'Pause' : 'Play').width(42).height(42)
    .backgroundColor(WHITE).enabled(ready()).onClick(action)
  }

  @Builder
  private transport() {
    Row() {
      Row({ space: 4 }) {
        Text(timecode(this.project.positionMs)).id('player_time').fontColor(LIME)
          .fontFamily('monospace').fontSize(this.panelWidth() < 330 ? 10 : 12)
        Text('/').fontColor(MIST).fontSize(12)
        Text(timecode(this.project.durationMs)).id('player_total').fontColor(MIST)
          .fontFamily('monospace').fontSize(this.panelWidth() < 330 ? 10 : 12)
      }.layoutWeight(1)
      this.playButton('player_play', () => this.playing, () => this.ready, () => this.toggle())
      Row({ space: 2 }) {
        this.icon('player_mute', () => this.project.muted ? 'Unmute' : 'Mute',
          () => this.project.muted ? $r('app.media.muted') : $r('app.media.speaker'), () => true,
          () => this.commit((next: Project) => next.muted = !next.muted))
        this.icon('player_expand', () => this.expanded ? 'Collapse' : 'Full screen', () => $r('app.media.expand'),
          () => true, () => {
            this.expanded = !this.expanded;
            this.record();
          })
      }.layoutWeight(1).justifyContent(FlexAlign.End)
    }
    .width(this.panelWidth()).height(62)
  }

  @Builder
  private ruler() {
    Row() {
      ForEach([0, 1, 2, 3, 4], (tick: number) => {
        Text(Number((tick * this.project.durationMs / 4000).toFixed(1)).toString() + 's')
          .fontSize(10).fontFamily('monospace').fontColor(MIST)
        if (tick !== 4) {
          Text('·   ·   ·').fontSize(11).textAlign(TextAlign.Center).fontColor('#838891').layoutWeight(1)
        }
      })
    }
    .id('timeline_ruler').width('100%').height(28)
    .onClick((event: ClickEvent) => this.seek(this.project.length * event.x / this.trackWidth))
  }

  private tile(index: number, slot: number, count: number): image.PixelMap {
    const clip = this.project.clips[index];
    const ms = clip.start + (slot + 0.5) / count * clip.length;
    return this.frames[Math.min(this.frames.length - 1, Math.floor(ms / 500))];
  }

  private tiles(index: number): number[] {
    const width = this.trackWidth * this.project.clips[index].length / this.project.length;
    const result: number[] = [];
    for (let i = 0; i < Math.ceil(width / 54); i++) {
      result.push(i);
    }
    return result;
  }

  @Builder
  private clipStrip(index: number) {
    Row() {
      if (this.frames.length > 0) {
        ForEach(this.tiles(index), (slot: number) => {
          Image(this.tile(index, slot, this.tiles(index).length)).objectFit(ImageFit.Cover)
            .layoutWeight(1).height('100%')
            .colorFilter(imageTint(this.project.filter, this.project.saturation))
            .contrast(imageContrast(this.project.filter, this.project.contrast))
            .brightness(1 + this.project.brightness / 100)
        })
      }
    }
    .id('clip_' + index).accessibilityText('Clip ' + (index + 1))
    .layoutWeight(this.project.clips[index].length).height(this.stripHeight())
    .border({ width: 2, color: this.project.selected === index ? LIME : INK, radius: 7 })
    .backgroundColor(RAISED).clip(true).opacity(this.project.selected === index ? 1 : 0.6)
    .onClick(() => {
      this.seek(this.project.offset(index) + this.project.clips[index].length / 2);
    })
  }

  @Builder
  private handle(leading: boolean) {
    Row() {
      Row().width(3).height(20).borderRadius(1.5).backgroundColor(INK)
    }
    .id(leading ? 'trim_start_handle' : 'trim_end_handle').width(12).height(this.stripHeight())
    .justifyContent(FlexAlign.Center).backgroundColor(LIME).borderRadius(5)
    .position({
      x: this.project.offset(this.project.selected + (leading ? 0 : 1)) / this.project.length *
        this.trackWidth - (leading ? 0 : 12),
      y: 0
    })
    .gesture(PanGesture({ direction: PanDirection.Horizontal, distance: 2 })
      .onActionStart(() => {
        this.scrubbing = true;
        this.pause();
        this.refreshStill();
      })
      .onActionEnd((event: GestureEvent) => {
        this.trim(leading, Math.round(event.offsetX / this.trackWidth * this.project.length));
        this.finishScrub();
      })
      .onActionCancel(() => this.finishScrub()))
  }

  @Builder
  private timeline() {
    Column() {
      Row({ space: 7 }) {
        Image($r('app.media.film')).height(17).width(17).opacity(0.7)
        Text('Clip ' + (this.project.selected + 1) + ' of ' + this.project.clips.length)
          .id('clip_count').fontSize(14).fontWeight(FontWeight.Medium).fontColor(WHITE)
        Text('·   Coast.mp4').fontSize(14).fontColor(MIST)
        Blank()
        this.icon('clip_delete', () => 'Delete selected clip', () => $r('app.media.delete'),
          () => this.project.clips.length > 1,
          () => this.commit((next: Project) => next.remove()))
      }
      .width('100%').height(40)
      this.ruler()
      Stack({ alignContent: Alignment.Start }) {
        Row() {
          ForEach(this.project.clips, (_clip: Clip, index: number) => {
            this.clipStrip(index)
          }, (clip: Clip, index: number) => index + ':' + clip.start + ':' + clip.end + ':' +
            this.project.filter + ':' + this.project.brightness + ':' + this.project.contrast + ':' + this.project.saturation)
        }.width('100%').height(this.stripHeight())
        .gesture(PanGesture({ direction: PanDirection.Horizontal, distance: 5 })
          .onActionStart(() => {
            this.scrubbing = true;
            this.scrubStart = this.project.position;
            this.pause();
            this.refreshStill();
          })
          .onActionUpdate((event: GestureEvent) =>
            this.seek(this.scrubStart + event.offsetX * this.project.length / this.trackWidth))
          .onActionEnd(() => this.finishScrub())
          .onActionCancel(() => this.finishScrub()))
        if (this.tool === 'trim' && this.trackWidth * this.project.clip.length / this.project.length > 36) {
          this.handle(true)
          this.handle(false)
        }
        Column() {
          Row().width(10).height(6).borderRadius(2).backgroundColor(WHITE)
          Row().width(2).height(this.stripHeight() + 9).backgroundColor(WHITE)
        }
        .hitTestBehavior(HitTestMode.None).shadow({ radius: 2, color: '#AA000000' })
        .position({ x: this.project.position * this.trackWidth / this.project.length - 5, y: -8 })
      }
      .width('100%').height(this.stripHeight())
      .onAreaChange((_old: Area, area: Area) => this.trackWidth = Number(area.width))
    }
    .width(this.panelWidth()).backgroundColor(PANEL).borderRadius(17)
    .padding({ top: 4, left: 13, right: 13, bottom: 17 })
  }

  @Builder
  private toolButton(name: string, label: string, icon: Resource) {
    Button({ type: ButtonType.Normal }) {
      Column({ space: 7 }) {
        Image(icon).width(23).height(23).colorFilter(this.tool === name ? LIME_TINT : WHITE_TINT)
        Text(label).fontSize(12).fontWeight(FontWeight.Medium).fontColor(this.tool === name ? LIME : WHITE)
      }
    }
    .id('tool_' + name).accessibilityText(label).layoutWeight(1).height(60)
    .borderRadius(13).backgroundColor(this.tool === name ? '#2A321F' : Color.Transparent)
    .enabled(name !== 'split' || this.project.canSplit).opacity(name !== 'split' || this.project.canSplit ? 1 : 0.3)
    .onClick(() => this.chooseTool(name))
  }

  @Builder
  private tools() {
    Row() {
      this.toolButton('trim', 'Trim', $r('app.media.trim'))
      this.toolButton('split', 'Split', $r('app.media.split'))
      this.toolButton('crop', 'Crop', $r('app.media.crop'))
      this.toolButton('filter', 'Filter', $r('app.media.filter'))
      this.toolButton('adjust', 'Adjust', $r('app.media.adjust'))
      this.toolButton('speed', 'Speed', $r('app.media.speed'))
    }.width(this.panelWidth()).height(84)
  }

  @Builder
  private choice(id: string, label: string, active: () => boolean, enabled: () => boolean, action: () => void) {
    Button({ type: ButtonType.Normal }) {
      Text(label).fontColor(active() ? INK : WHITE).fontWeight(FontWeight.Medium)
        .minFontSize(10).maxFontSize(13).maxLines(1).textAlign(TextAlign.Center).width('100%')
    }
    .id(id).accessibilityText(label).height(45).layoutWeight(1).borderRadius(11).padding(0)
    .backgroundColor(active() ? LIME : RAISED).enabled(enabled()).opacity(enabled() ? 1 : 0.35)
    .onClick(action)
  }

  @Builder
  private trimGroup(leading: boolean) {
    Column({ space: 12 }) {
      Row() {
        Text(leading ? 'In' : 'Out').fontSize(14).fontWeight(FontWeight.Medium).fontColor(WHITE)
        Blank()
        Text(timecode(leading ? this.project.clip.start : this.project.clip.end))
          .id(leading ? 'trim_start' : 'trim_end').fontFamily('monospace').fontSize(12).fontColor(MIST)
      }.width('100%')
      Row({ space: 4 }) {
        this.choice(leading ? 'trim_start_minus' : 'trim_end_minus', '−0.5s', () => false,
          () => this.project.limit(leading, -500) !== 0, () => this.trim(leading, -500))
        this.choice(leading ? 'trim_start_plus' : 'trim_end_plus', '+0.5s', () => false,
          () => this.project.limit(leading, 500) !== 0, () => this.trim(leading, 500))
      }.width('100%')
    }.layoutWeight(1)
  }

  @Builder
  private speedPanel() {
    Row() {
      Text('Speed').fontColor(WHITE).fontSize(15).fontWeight(FontWeight.Medium)
      Blank()
      Text(timecode(this.project.durationMs)).id('speed_duration').fontColor(MIST)
        .fontFamily('monospace').fontSize(13)
    }.width('100%')
    Row({ space: this.panelWidth() < 330 ? 2 : 3 }) {
      ForEach(SPEEDS, (speed: Speed) => {
        this.choice(speed.id, speed.rate.toString() + '×', () => speed.rate === this.project.speed, () => true, () => {
          if (this.project.speed !== speed.rate) {
            this.commit((next: Project) => next.speed = speed.rate);
          } else {
            this.record();
          }
        })
      })
    }.width('100%')
  }

  @Builder
  private adjustmentRow(id: string, minus: string, plus: string, valueId: string) {
    Row({ space: 5 }) {
      this.choice(minus, '−', () => false, () => this.amount() > -100,
        () => this.adjust(this.amount() - 10))
      Slider({ value: this.amount(), min: -100, max: 100, step: 10 })
        .id(id).layoutWeight(4).selectedColor(LIME).blockColor(WHITE).trackColor('#43484F')
        .onChange((value: number, mode: SliderChangeMode) => {
          if (mode === SliderChangeMode.End || mode === SliderChangeMode.Click) {
            this.adjust(value);
          }
        })
      this.choice(plus, '+', () => false, () => this.amount() < 100,
        () => this.adjust(this.amount() + 10))
      Text((this.amount() > 0 ? '+' : '') + this.amount())
        .id(valueId).fontColor(LIME).fontFamily('monospace').fontSize(14).width(41).textAlign(TextAlign.End)
    }.width('100%')
  }

  @Builder
  private adjustPanel() {
    Row({ space: 5 }) {
      this.choice('adjust_brightness_tab', 'Brightness', () => this.adjustment === 'Brightness', () => true,
        () => this.adjustment = 'Brightness')
      this.choice('adjust_contrast_tab', 'Contrast', () => this.adjustment === 'Contrast', () => true,
        () => this.adjustment = 'Contrast')
      this.choice('adjust_saturation_tab', 'Saturation', () => this.adjustment === 'Saturation', () => true,
        () => this.adjustment = 'Saturation')
    }.width('100%')
    if (this.adjustment === 'Contrast') {
      this.adjustmentRow('adjust_contrast', 'adjust_contrast_minus', 'adjust_contrast_plus', 'adjust_contrast_value')
    } else if (this.adjustment === 'Saturation') {
      this.adjustmentRow('adjust_saturation', 'adjust_saturation_minus', 'adjust_saturation_plus', 'adjust_saturation_value')
    } else {
      this.adjustmentRow('adjust_brightness', 'adjust_brightness_minus', 'adjust_brightness_plus', 'adjust_brightness_value')
    }
  }

  @Builder
  private inspector() {
    Column({ space: 13 }) {
      if (this.tool === 'trim') {
        Row({ space: 15 }) {
          this.trimGroup(true)
          this.trimGroup(false)
        }.width('100%')
      } else if (this.tool === 'speed') {
        this.speedPanel()
      } else if (this.tool === 'adjust') {
        this.adjustPanel()
      } else if (this.tool === 'crop') {
        Row({ space: 6 }) {
          ForEach(CROPS, (crop: Crop) => {
            Button({ type: ButtonType.Normal }) {
              Column({ space: 8 }) {
                Stack() {
                  Row().height(Math.min(27, 32 / crop.ratio)).width(Math.min(32, 27 * crop.ratio))
                    .border({ width: 2, color: this.project.crop === crop.label ? LIME : WHITE, radius: 3 })
                }.height(28)
                Text(crop.label).fontSize(13).fontColor(this.project.crop === crop.label ? LIME : WHITE)
              }
            }
            .id(crop.id).accessibilityText(crop.label).layoutWeight(1).height(75).padding(0)
            .backgroundColor(RAISED).borderRadius(10)
            .border({ width: 1.5, color: this.project.crop === crop.label ? LIME : Color.Transparent, radius: 10 })
            .onClick(() => {
              if (crop.label !== this.project.crop) {
                this.commit((next: Project) => next.crop = crop.label);
              } else {
                this.record();
              }
            })
          })
        }.width('100%')
      } else {
        Row({ space: 7 }) {
          ForEach(FILTERS, (name: string) => {
            Button({ type: ButtonType.Normal }) {
              Column({ space: 5 }) {
                if (this.frames.length > 0) {
                  Image(this.frames[Math.floor(this.frames.length / 2)]).height(45).width('100%')
                    .colorFilter(imageTint(name, this.project.saturation))
                    .contrast(imageContrast(name, this.project.contrast))
                    .brightness(1 + this.project.brightness / 100)
                    .objectFit(ImageFit.Cover).borderRadius(6)
                }
                Text(name).maxLines(1).minFontSize(10).maxFontSize(13)
                  .fontColor(this.project.filter === name ? LIME : WHITE)
              }.padding(4)
            }
            .id('filter_' + name.toLowerCase()).accessibilityText(name).layoutWeight(1).height(80).padding(0)
            .backgroundColor(RAISED).borderRadius(10)
            .border({ width: 1.5, color: this.project.filter === name ? LIME : Color.Transparent, radius: 10 })
            .onClick(() => {
              if (this.project.filter !== name) {
                this.commit((next: Project) => next.filter = name);
              } else {
                this.record();
              }
            })
          })
        }.width('100%')
      }
    }
    .justifyContent(FlexAlign.Center).padding({ left: 13, right: 13 })
    .height(114).width(this.panelWidth()).backgroundColor(PANEL).borderRadius(17)
  }

  @Builder
  private exportPanel() {
    Column({ space: 16 }) {
      Row() {
        Text(this.screen === 'export' ? 'Exporting…' : this.screen === 'error' ? this.errorTitle :
          this.previewReady ? 'Video ready' : 'Opening video…')
          .id('export_status').fontSize(22).fontWeight(FontWeight.Bold).fontColor(WHITE)
        Blank()
        if (this.screen !== 'export') {
          Button('Done').id('export_done').fontColor(INK).backgroundColor(LIME)
            .height(36).fontSize(14).width(78).onClick(() => this.closeExport())
        }
      }.width('100%').height(50)
      if (this.screen === 'preview') {
        Stack() {
          XComponent({ id: 'rendered', type: XComponentType.TEXTURE, controller: this.previewSurface })
            .id('export_video').width(this.exportWidth()).height(this.exportWidth() / this.ratio())
            .borderRadius(12).clip(true).onLoad(() => this.loadPreview())
          if (!this.previewReady) {
            LoadingProgress().color(LIME).width(32).height(32)
          }
        }.width('100%').layoutWeight(1)
        Row({ space: 12 }) {
          this.playButton('export_play', () => this.previewPlaying, () => this.previewReady, () => this.togglePreview())
          Slider({ value: this.previewPosition, min: 0, max: Math.max(1, this.previewDuration) })
            .id('export_seek').layoutWeight(1).selectedColor(LIME).blockColor(WHITE)
            .onChange((value: number, mode: SliderChangeMode) => {
              if (this.previewReady && (mode === SliderChangeMode.End || mode === SliderChangeMode.Click)) {
                this.preview?.seek(Math.round(value), media.SeekMode.SEEK_CLOSEST);
              }
            })
          Text(timecode(this.previewPosition)).id('export_time').fontFamily('monospace').fontColor(WHITE).fontSize(13)
        }.width('100%')
        Text('Cutleaf.mp4   ·   ' + this.project.crop + '   ·   ' + timecode(this.project.durationMs))
          .id('export_details').fontColor(MIST).fontSize(14)
      } else {
        Blank()
        if (this.screen === 'export') {
          LoadingProgress().width(48).height(48).color(LIME)
          Text('MP4   ·   H.264   ·   30 fps').fontColor(MIST).fontSize(14)
        } else {
          Text(this.errorMessage).id('export_error').fontColor(MIST).fontSize(15)
        }
        Blank()
      }
    }
    .width('100%').height('100%').backgroundColor(INK).padding(22)
  }

  build() {
    Stack() {
      Scroll() {
        Column() {
          if (!this.expanded) {
            this.header()
          }
          this.monitor()
          this.transport()
          if (!this.expanded) {
            this.timeline()
            this.tools()
            this.inspector()
          }
        }
        .width('100%').padding({ bottom: this.expanded ? 0 : 12 })
      }
      .width('100%').height('100%').align(Alignment.Top).scrollBar(BarState.Off)
      .visibility(this.screen === 'editor' ? Visibility.Visible : Visibility.Hidden)
      if (this.screen !== 'editor') {
        this.exportPanel()
      }
    }
    .backgroundColor(INK).height('100%').width('100%')
    .onAreaChange((_old: Area, area: Area) => {
      this.widthVp = Number(area.width);
      this.heightVp = Number(area.height);
    })
  }
}
