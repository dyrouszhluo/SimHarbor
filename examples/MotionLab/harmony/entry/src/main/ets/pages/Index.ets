import { MotionSpec } from './MotionSpec';
import { common } from '@kit.AbilityKit';
import { AnimatorOptions, AnimatorResult, FrameCallback } from '@kit.ArkUI';
import { AnimationWatch, Observation } from '@simharbor/watch';
import { fileIo as fs } from '@kit.CoreFileKit';
import { decodePlayback, interpolate, Playback, ReplayClock, scrollPixels } from './Playback';
import { DEBUG } from 'BuildProfile';
import { FrameBurst } from './FrameBurst';

const NAMES: string[] = ['lab-sheet', 'lab-pair-a', 'lab-pair-b', 'lab-scroll', 'lab-replay'];
const SCENES: string[] = ['sheet', 'sheet-wrong-way', 'pair', 'pair-drift', 'system-scroll', 'fitted-scroll', 'linear-scroll', 'paired-scroll'];

class ScrollFrame extends FrameCallback {
  private step: (ts: number) => void;
  constructor(step: (ts: number) => void) {
    super();
    this.step = step;
  }
  onFrame(ts: number): void { this.step(ts); }
  onIdle(_remaining: number): void {}
}

@Entry
@Component
struct Index {
  @State private scene: string = 'sheet';
  @State private offsets: number[] = [0, 0, 0];
  @State private recording: boolean = false;
  @State private moving: boolean = false;
  @State private connected: boolean = false;
  private scroller: Scroller = new Scroller();
  @State private quarterWidth: number = 0;
  @State private scrollY: number = 0;
  @State private invalidFile: boolean = false;
  private player?: AnimatorResult;
  private driver?: ScrollFrame;
  private burst?: FrameBurst;
  private watch?: AnimationWatch;
  private goals: number[] = [0, 0, 0, 0];
  private targets: string[] = [];

  onPageShow(): void {
    if (!DEBUG || this.watch) return;
    const ctx = this.getUIContext().getHostContext() as common.UIAbilityContext;
    const readers = new Map<string, () => Observation | undefined>();
    NAMES.forEach((name: string, i: number) => {
      readers.set(name, () => this.observe(i));
    });
    this.watch = AnimationWatch.open(ctx, {
      defaults: NAMES.slice(0, 3),
      targets: readers,
      prepare: (targets: string[]) => {
        this.reset();
        this.targets = targets;
        this.scene = targets.includes(NAMES[0]) ? 'sheet' :
          targets.includes(NAMES[3]) && targets.includes(NAMES[4]) ? 'paired-scroll' :
          targets.includes(NAMES[3]) ? 'linear-scroll' : 'pair';
        this.recording = true;
      },
      animate: (scene: string, targets: string[]) => this.play(scene, targets),
      finish: () => {
        this.recording = false;
        if (this.scene.endsWith('-scroll')) this.reset();
      }
    });
    this.connected = this.watch !== undefined;
  }

  onPageHide(): void {
    this.watch?.close();
    this.watch = undefined;
    this.connected = false;
    this.reset();
  }

  private observe(index: number): Observation | undefined {
    const node = this.getUIContext().getAttachedFrameNodeById(NAMES[index === 4 ? 3 : index]);
    if (!node) return undefined;
    // Measure the untransformed registration anchor in window vp.
    const origin = node.getPositionToWindow();
    if (index === 3 || index === 4) {
      if (!this.scene.endsWith('-scroll')) return undefined;
      if (index === 4 && this.scene !== 'paired-scroll') return undefined;
      // Read the rendered card, including its actual parent scroll or translation.
      // Neither the planned position nor a fitted sample is an observation.
      const card = this.getUIContext().getAttachedFrameNodeById(
        index === 3 && (this.scene === 'system-scroll' || this.scene === 'paired-scroll') ?
          'system-card' : 'replay-card');
      if (!card) return undefined;
      const actual = card.getPositionToWindowWithTransform();
      const x = Number(actual.x) + 88;
      const y = Number(origin.y) + 240;
      return {
        value: [x, Number(actual.y) + 20, 176, 40, 1, 0],
        goal: [x, y + this.goals[3], 176, 40, 1, 0]
      };
    }
    if (this.scene.endsWith('-scroll')) return undefined;
    const width = index === 0 ? MotionSpec.cardWidth : MotionSpec.pairWidth;
    const x = Number(origin.x) + width / 2;
    const y = Number(origin.y) + MotionSpec.height / 2;
    const visible = this.scene.startsWith('pair') === (index !== 0) ? 1 : 0;
    return {
      value: [x, y + this.offsets[index], width, MotionSpec.height, visible, 0],
      goal: [x, y + this.goals[index], width, MotionSpec.height, visible, 0]
    };
  }

  private reset(): void {
    this.burst?.cancel();
    this.burst = undefined;
    this.driver = undefined;
    const old = this.player;
    this.player = undefined;
    old?.cancel();
    this.moving = false;
    this.offsets = [0, 0, 0];
    this.goals = [0, 0, 0, 0];
    this.invalidFile = false;
    this.scrollY = 0;
    if (this.scene === 'system-scroll' || this.scene === 'paired-scroll') {
      this.scroller.scrollTo({ xOffset: 0, yOffset: 0, animation: false });
      if (this.scene === 'paired-scroll') this.scene = 'linear-scroll';
    }
  }

  private readPlayback(): Playback {
    const ctx = this.getUIContext().getHostContext() as common.UIAbilityContext;
    const path = ctx.getApplicationContext().filesDir + '/SimHarborMotion.json';
    const stat = fs.lstatSync(path);
    if (!stat.isFile() || stat.isSymbolicLink() || stat.size < 1 || stat.size > 16384) {
      throw new Error('Invalid playback file');
    }
    return decodePlayback(fs.readTextSync(path, { length: stat.size }));
  }

  private play(scene: string, targets: string[]): boolean {
    if (!SCENES.includes(scene) || this.moving) return false;
    const paired = scene === 'paired-scroll';
    if (paired && (!DEBUG || !this.recording || this.quarterWidth <= 0)) return false;
    const pair = scene === 'pair' || scene === 'pair-drift';
    const scroll = scene.endsWith('-scroll');
    const names = scroll ? [NAMES[3]] : pair ? NAMES.slice(1, 3) : [NAMES[0]];
    if (!names.every((name: string) => targets.includes(name))) return false;
    if (this.recording && this.goals.some((v: number) => v !== 0)) return false;
    let playback: Playback | undefined;
    if (paired || scene === 'fitted-scroll' || scene === 'linear-scroll') {
      try {
        playback = this.readPlayback();
      } catch {
        if (paired || scene === 'fitted-scroll') {
          this.invalidFile = true;
          return false;
        }
      }
    }
    this.reset();
    this.scene = scene;
    if (paired) {
      const ctx = this.getUIContext().getHostContext() as common.UIAbilityContext;
      this.burst = FrameBurst.open(this.getUIContext(), ctx.getApplicationContext().filesDir);
    }
    const dy = MotionSpec.travel;
    this.goals = scroll ? [0, 0, 0, paired ? 0 : -160] : pair ? [0, dy, dy, 0] : [dy, 0, 0, 0];
    if (scene === 'system-scroll') {
      // A boolean selects the ArkUI default spring, with no supplied curve or duration.
      this.moving = true;
      this.scroller.scrollTo({ xOffset: 0, yOffset: 160, animation: true });
      return true;
    }
    if (scroll) {
      const values: number[] = scene !== 'linear-scroll' && playback ? playback.progress : [0, 1];
      this.playTable(values, playback?.durationMs ?? 250, paired);
      return true;
    }
    const options: AnimatorOptions = {
      duration: MotionSpec.durationMs, delay: 0, easing: 'linear', fill: 'forwards',
      direction: 'normal', iterations: 1, begin: 0, end: 1
    };
    const player = this.getUIContext().createAnimator(options);
    this.player = player;
    this.moving = true;
    player.onFrame = (t: number) => {
      if (this.player !== player) return;
      const at = MotionSpec.reverseAt;
      const y = MotionSpec.reverseY;
      const down = MotionSpec.easingQuadratic ? dy * t * t : dy * t;
      const lag = MotionSpec.pairLagEasingQuadratic ? dy * t * t : dy * t;
      const sheet = scene === 'sheet-wrong-way' ?
        (t < at ? y * t / at : y + (dy - y) * (t - at) / (1 - at)) : down;
      this.offsets = pair ? [0, down, scene === 'pair-drift' ? lag : down] : [sheet, 0, 0];
    };
    player.onFinish = () => {
      if (this.player !== player) return;
      this.player = undefined;
      this.moving = false;
    };
    player.play();
    return true;
  }

  private playTable(progress: number[], duration: number, paired: boolean): void {
    const context = this.getUIContext();
    const travel = Math.round(context.vp2px(160));
    this.moving = true;
    const clock = new ReplayClock(paired ? 200 : 0);
    const driver = new ScrollFrame((ts: number) => {
      if (this.driver !== driver) return;
      const elapsed = clock.advance(ts);
      if (elapsed === undefined) {
        context.postFrameCallback(driver);
        return;
      }
      // Issue the native command and replay sample zero on the same refresh.
      // From here the right card uses only the clock and the loaded table.
      if (paired && elapsed === 0) {
        this.goals[3] = -160;
        this.scroller.scrollTo({ xOffset: 0, yOffset: 160, animation: true });
      }
      const t = elapsed / duration;
      this.scrollY = -context.px2vp(scrollPixels(interpolate(progress, t), travel));
      if (t < 1) context.postFrameCallback(driver);
      else {
        this.driver = undefined;
        this.moving = false;
      }
    });
    this.driver = driver;
    context.postFrameCallback(driver);
  }

  @Builder
  private action(label: string, name: string) {
    Button(label).fontSize(15).height(44).layoutWeight(1)
      .backgroundColor('#20374D').fontColor(Color.White).id(name)
      .enabled(!this.moving && (!this.recording || !this.goals.some((v: number) => v !== 0)))
      .onClick(() => { this.play(name, this.recording ? this.targets : NAMES); })
  }

  @Builder
  private card(index: number) {
    Stack() {
      Circle().width(MotionSpec.dot).height(MotionSpec.dot).fill(Color.White)
    }.width(index === 0 ? MotionSpec.cardWidth : MotionSpec.pairWidth).height(MotionSpec.height).borderRadius(MotionSpec.radius)
      .backgroundColor(index === 2 ? MotionSpec.secondary : MotionSpec.primary)
      .id(NAMES[index]).translate({ y: this.offsets[index] })
      .opacity(!this.scene.endsWith('-scroll') && this.scene.startsWith('pair') === (index !== 0) ? 1 : 0)
  }

  @Builder
  private scrollCard(name: string) {
    Stack() {
      Circle().width(12).height(12).fill(Color.White)
    }.width(176).height(40).borderRadius(12).backgroundColor('#2563EB').id(name)
  }

  build() {
    Stack() {
      // Keep the registration anchors attached for the baseline before play().
      Stack() {
        this.card(0)
        Row({ space: MotionSpec.pairGap }) {
          this.card(1)
          this.card(2)
        }
      }.offset({ y: -MotionSpec.travel / 2 })

      // Both cards start 240 vp below the viewport top, 80 vp below center.
      Stack() {
        Scroll(this.scroller) {
          Stack() {
            this.scrollCard('system-card')
          }.width(176).height(480)
        }.width(176).height(320).scrollBar(BarState.Off)
          .translate({ x: this.scene === 'paired-scroll' ? -this.quarterWidth : 0 })
          .opacity(this.scene === 'system-scroll' || this.scene === 'paired-scroll' ? 1 : 0)
          .onScrollStop(() => {
            if (this.scene === 'system-scroll' && this.scroller.currentOffset().yOffset > 159) {
              this.moving = false;
            }
          })

        Stack() {
          this.scrollCard('replay-card')
        }.width(176).height(40)
          .translate({ x: this.scene === 'paired-scroll' ? this.quarterWidth : 0, y: 80 + this.scrollY })
          .opacity(this.scene === 'linear-scroll' || this.scene === 'fitted-scroll' ||
            this.scene === 'paired-scroll' ? 1 : 0)
      }.width(this.scene === 'paired-scroll' ? '100%' : 176).height(320).id(NAMES[3]).hitTestBehavior(HitTestMode.None)
        .backgroundColor(this.scene === 'paired-scroll' ? '#F2F6FC' : Color.Transparent)

      Column({ space: 14 }) {
        Text('Motion Lab').fontSize(28).fontWeight(FontWeight.Bold).fontColor('#142A3E')
        Text(this.connected ? '已启用动画观测' : '仅本地预览').fontSize(14).fontColor('#186A5D')
        Blank()
        Text(this.invalidFile ? '请先导入有效的 SimHarborMotion.json' :
          this.scene.endsWith('-scroll') ? '上移 160 vp' : '下移 ' + MotionSpec.travel + ' vp  ·  ' + MotionSpec.durationMs + ' ms').fontSize(14).fontColor('#4C6274')
        Row({ space: 12 }) {
          this.action('单向下移', 'sheet')
          this.action('先上移再下移', 'sheet-wrong-way')
        }.width('100%')
        Row({ space: 12 }) {
          this.action('双列同步', 'pair')
          this.action('双列错位', 'pair-drift')
        }.width('100%')
        Row({ space: 8 }) {
          this.action('系统滚动', 'system-scroll')
          this.action('拟合回放', 'fitted-scroll')
          this.action('线性对照', 'linear-scroll')
        }.width('100%')
      }.width('100%').height('100%').padding({ top: 48, bottom: 48, left: 22, right: 22 })
        .opacity(this.recording ? 0 : 1)
    }.width('100%').height('100%').backgroundColor(this.scene.endsWith('-scroll') ? '#F2F6FC' : MotionSpec.background)
      .onAreaChange((_old: Area, area: Area) => { this.quarterWidth = Number(area.width) / 4; })
  }
}
