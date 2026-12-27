import { common } from '@kit.AbilityKit';
import { fileIo as fs } from '@kit.CoreFileKit';
import { image } from '@kit.ImageKit';
import { media } from '@kit.MediaKit';
import { SOURCE_MS } from '../editor/Project';

export interface Speed {
  id: string;
  rate: number;
  playback: media.PlaybackSpeed;
}

export const SPEEDS: Speed[] = [
  { id: 'speed_half', rate: 0.5, playback: media.PlaybackSpeed.SPEED_FORWARD_0_50_X },
  { id: 'speed_075x', rate: 0.75, playback: media.PlaybackSpeed.SPEED_FORWARD_0_75_X },
  { id: 'speed_1x', rate: 1, playback: media.PlaybackSpeed.SPEED_FORWARD_1_00_X },
  { id: 'speed_125x', rate: 1.25, playback: media.PlaybackSpeed.SPEED_FORWARD_1_25_X },
  { id: 'speed_15x', rate: 1.5, playback: media.PlaybackSpeed.SPEED_FORWARD_1_50_X },
  { id: 'speed_175x', rate: 1.75, playback: media.PlaybackSpeed.SPEED_FORWARD_1_75_X },
  { id: 'speed_2x', rate: 2, playback: media.PlaybackSpeed.SPEED_FORWARD_2_00_X }
];

// Use separate file descriptions for playback, thumbnail decoding and export.
// The resource manager can reuse a raw fd until closeRawFd is called.
export async function stageSource(context: common.UIAbilityContext): Promise<string> {
  const path = context.cacheDir + '/Cutleaf-preview.mp4';
  const bytes = await context.resourceManager.getRawFileContent('Coast.mp4');
  const file = await fs.open(path, fs.OpenMode.CREATE | fs.OpenMode.TRUNC | fs.OpenMode.WRITE_ONLY);
  try {
    if (await fs.write(file.fd, bytes.buffer) !== bytes.byteLength) {
      throw new Error('Cannot prepare Coast.mp4');
    }
  } finally {
    await fs.close(file);
  }
  return path;
}

export async function filmstrip(path: string, receive: (frame: image.PixelMap) => boolean): Promise<void> {
  const file = await fs.open(path, fs.OpenMode.READ_ONLY);
  try {
    const generator = await media.createAVImageGenerator();
    try {
      generator.fdSrc = { fd: file.fd };
      for (let ms = 250; ms < SOURCE_MS; ms += 500) {
        const frame = await generator.fetchFrameByTime(ms * 1000, media.AVImageQueryOptions.AV_IMAGE_QUERY_CLOSEST,
          { width: 256, height: 144 });
        if (!receive(frame)) {
          await frame.release();
          break;
        }
      }
    } finally {
      await generator.release();
    }
  } finally {
    await fs.close(file);
  }
}
