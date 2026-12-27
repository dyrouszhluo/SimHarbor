import { common } from '@kit.AbilityKit';
import { AnimatorOptions, AnimatorResult } from '@kit.ArkUI';
import { AnimationWatch, Observation } from '@simharbor/watch';
import { DEBUG } from 'BuildProfile';

const NAMES: string[] = ['lab-sheet', 'lab-pair-a', 'lab-pair-b'];
const SCENES: string[] = ['sheet', 'sheet-wrong-way', 'pair', 'pair-drift'];

@Entry
@Component
struct Index {
  @State private scene: string = 'sheet';
  @State private offsets: number[] = [0, 0, 0];
  @State private recording: boolean = false;
  @State private moving: boolean = false;
  @State private connected: boolean = false;
  private player?: AnimatorResult;
  private watch?: AnimationWatch;
  private goals: number[] = [0, 0, 0];
  private targets: string[] = [];
  private resting: number = -1;

  onPageShow(): void {
    if (!DEBUG || this.watch) return;
    const ctx = this.getUIContext().getHostContext() as common.UIAbilityContext;
    const readers = new Map<string, () => Observation | undefined>();
    NAMES.forEach((name: string, i: number) => {
      readers.set(name, () => this.observe(i));
    });
    this.watch = AnimationWatch.open(ctx, {
      defaults: NAMES,
      targets: readers,
      prepare: (targets: string[]) => {
        this.reset();
        this.targets = targets;
        this.scene = targets.includes(NAMES[0]) ? 'sheet' : 'pair';
        this.recording = true;
      },
      animate: (scene: string, targets: string[]) => this.play(scene, targets),
      finish: () => { this.recording = false; }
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
    const node = this.getUIContext().getAttachedFrameNodeById(NAMES[index]);
    if (!node) return undefined;
    // The animation only changes translate. Measure the untransformed origin in vp.
    const origin = node.getPositionToWindow();
    const width = index === 0 ? 176 : 72;
    const x = Number(origin.x) + width / 2;
    const y = Number(origin.y) + 20;
    const visible = this.scene.startsWith('pair') === (index !== 0) ? 1 : 0;
    return {
      value: [x, y + this.offsets[index], width, 40, visible, 0],
      goal: [x, y + this.goals[index], width, 40, visible, 0]
    };
  }

  private reset(): void {
    clearTimeout(this.resting);
    const old = this.player;
    this.player = undefined;
    old?.cancel();
    this.moving = false;
    this.offsets = [0, 0, 0];
    this.goals = [0, 0, 0];
  }

  private play(scene: string, targets: string[]): boolean {
    if (!SCENES.includes(scene) || this.moving) return false;
    const pair = scene.startsWith('pair');
    const names = pair ? NAMES.slice(1) : NAMES.slice(0, 1);
    if (!names.every((name: string) => targets.includes(name))) return false;
    if (this.recording && this.goals.some((v: number) => v !== 0)) return false;
    this.reset();
    this.scene = scene;
    this.goals = pair ? [0, 160, 160] : [160, 0, 0];
    const options: AnimatorOptions = {
      duration: 800, delay: 0, easing: 'linear', fill: 'forwards',
      direction: 'normal', iterations: 1, begin: 0, end: 1
    };
    const player = this.getUIContext().createAnimator(options);
    this.player = player;
    this.moving = true;
    this.watch?.sample();
    player.onFrame = (t: number) => {
      if (this.player !== player) return;
      const sheet = scene === 'sheet-wrong-way' ?
        (t < 0.2 ? -20 * t / 0.2 : -20 + 180 * (t - 0.2) / 0.8) : 160 * t;
      this.offsets = pair ? [0, 160 * t, scene === 'pair-drift' ? 160 * t * t : 160 * t] : [sheet, 0, 0];
      this.watch?.sample();
    };
    player.onFinish = () => {
      if (this.player !== player) return;
      this.player = undefined;
      this.moving = false;
      this.resting = setTimeout(() => { this.watch?.sample(); }, 80);
    };
    player.play();
    return true;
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
      Circle().width(12).height(12).fill(Color.White)
    }.width(index === 0 ? 176 : 72).height(40).borderRadius(12)
      .backgroundColor(index === 2 ? '#0D9488' : '#2563EB')
      .id(NAMES[index]).translate({ y: this.offsets[index] })
      .opacity(this.scene.startsWith('pair') === (index !== 0) ? 1 : 0)
  }

  build() {
    Stack() {
      // Keep all three nodes attached so a watch can sample the baseline before play().
      Stack() {
        this.card(0)
        Row({ space: 24 }) {
          this.card(1)
          this.card(2)
        }
      }.offset({ y: -80 })

      Column({ space: 14 }) {
        Text('Motion Lab').fontSize(28).fontWeight(FontWeight.Bold).fontColor('#142A3E')
        Text(this.connected ? '已启用动画观测' : '仅本地预览').fontSize(14).fontColor('#186A5D')
        Blank()
        Text('下移 160 vp  ·  800 ms').fontSize(14).fontColor('#4C6274')
        Row({ space: 12 }) {
          this.action('单向下移', 'sheet')
          this.action('先上移再下移', 'sheet-wrong-way')
        }.width('100%')
        Row({ space: 12 }) {
          this.action('双列同步', 'pair')
          this.action('双列错位', 'pair-drift')
        }.width('100%')
      }.width('100%').height('100%').padding({ top: 48, bottom: 48, left: 22, right: 22 })
        .opacity(this.recording ? 0 : 1)
    }.width('100%').height('100%').backgroundColor('#F2F6FC')
  }
}
