import { common } from '@kit.AbilityKit';
import cutleaf from 'libcutleaf.so';

export interface Segment {
  start: number;
  end: number;
  speed: number;
}

export interface ExportPlan {
  clips: Segment[];
  crop: string;
  filter: string;
  brightness: number;
  muted: boolean;
  contrast: number;
  saturation: number;
}

export async function render(context: common.UIAbilityContext, plan: ExportPlan): Promise<string> {
  const ranges: number[] = [];
  for (const clip of plan.clips) {
    ranges.push(clip.start, clip.end, clip.speed);
  }
  const output = context.filesDir + '/Cutleaf.mp4';
  const source = await context.resourceManager.getRawFd('Coast.mp4');
  try {
    await cutleaf.render(source.fd, source.offset, source.length, output, ranges,
      plan.crop, plan.filter, plan.brightness, plan.muted, plan.contrast, plan.saturation);
    return output;
  } finally {
    // A descriptor cleanup failure must not hide the actual render result.
    try {
      await context.resourceManager.closeRawFd('Coast.mp4');
    } catch {
      console.warn('Cutleaf could not close Coast.mp4');
    }
  }
}
