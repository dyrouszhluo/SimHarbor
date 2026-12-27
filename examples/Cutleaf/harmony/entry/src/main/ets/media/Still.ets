import { fileIo as fs } from '@kit.CoreFileKit';
import { image } from '@kit.ImageKit';
import { media } from '@kit.MediaKit';
import cutleaf from 'libcutleaf.so';
import { Project } from '../editor/Project';

interface SourceFrame {
  ms: number;
  width: number;
  height: number;
  format: string;
  pixels: ArrayBuffer;
}

async function unpack(frame: image.PixelMap, ms: number): Promise<SourceFrame> {
  const info = frame.getImageInfoSync();
  const width = info.size.width;
  const height = info.size.height;
  let format: string;
  let bytes = 4;
  switch (info.pixelFormat) {
    case image.PixelMapFormat.RGBA_8888:
      format = 'RGBA_8888';
      break;
    case image.PixelMapFormat.BGRA_8888:
      format = 'BGRA_8888';
      break;
    case image.PixelMapFormat.RGB_565:
      format = 'RGB_565';
      bytes = 2;
      break;
    case image.PixelMapFormat.RGB_888:
      format = 'RGB_888';
      bytes = 3;
      break;
    default:
      throw new Error('Unsupported preview format');
  }
  const pixels = new ArrayBuffer(width * height * bytes);
  await frame.readPixelsToBuffer(pixels);
  return { ms, width, height, format, pixels };
}

// One decoder and one ungraded frame per source. Only the latest request may publish.
export class StillPreview {
  private path: string;
  private file?: fs.File;
  private generator?: media.AVImageGenerator;
  private cached?: SourceFrame;
  private key: string = '';
  private version: number = 0;
  private timer: number = -1;
  private busy: boolean = false;
  private disposed: boolean = false;
  private pending?: Project;
  private show: (frame: image.PixelMap | undefined) => void;

  constructor(path: string, show: (frame: image.PixelMap | undefined) => void) {
    this.path = path;
    this.show = show;
  }

  update(project?: Project): void {
    if (this.disposed) {
      return;
    }
    const active = project !== undefined && (project.filter !== 'Original' || project.brightness !== 0 ||
      project.contrast !== 0 || project.saturation !== 0);
    const key = project && active ? [Math.min(project.cursor, project.clip.end - 1).toString(),
      project.filter, project.brightness.toString(), project.contrast.toString(), project.saturation.toString()].join(':') : '';
    if (key === this.key) {
      return;
    }
    this.key = key;
    this.version++;
    this.show(undefined);
    clearTimeout(this.timer);
    this.pending = undefined;
    if (project && active) {
      const snapshot = project.copy();
      this.timer = setTimeout(() => {
        this.pending = snapshot;
        this.run();
      }, 70);
    }
  }

  private async decode(ms: number): Promise<SourceFrame> {
    if (this.cached && this.cached.ms === ms) {
      return this.cached;
    }
    if (!this.generator) {
      this.file = await fs.open(this.path, fs.OpenMode.READ_ONLY);
      this.generator = await media.createAVImageGenerator();
      this.generator.fdSrc = { fd: this.file.fd };
    }
    const frame = await this.generator.fetchFrameByTime(ms * 1000,
      media.AVImageQueryOptions.AV_IMAGE_QUERY_CLOSEST, { width: 1280, height: 720 });
    try {
      this.cached = await unpack(frame, ms);
      return this.cached;
    } finally {
      await frame.release();
    }
  }

  private async run(): Promise<void> {
    if (this.busy || this.disposed || !this.pending) {
      return;
    }
    this.busy = true;
    const project = this.pending;
    this.pending = undefined;
    const version = this.version;
    try {
      const source = await this.decode(Math.min(project.cursor, project.clip.end - 1));
      if (version !== this.version) {
        return;
      }
      const rgba = await cutleaf.gradeFrame(source.pixels, source.width, source.height, source.format,
        project.filter, project.brightness / 100, project.contrast / 100, project.saturation / 100);
      if (version !== this.version) {
        return;
      }
      const result = await image.createPixelMap(rgba, {
        size: { width: source.width, height: source.height },
        srcPixelFormat: image.PixelMapFormat.RGBA_8888,
        pixelFormat: image.PixelMapFormat.RGBA_8888
      });
      if (version === this.version) {
        this.show(result);
      } else {
        await result.release();
      }
    } catch {
      console.warn('Cutleaf: paused preview unavailable');
      if (version === this.version) {
        this.key = '';
      }
      await this.close();
    } finally {
      this.busy = false;
      if (this.disposed) {
        await this.close();
      } else if (this.pending) {
        this.run();
      }
    }
  }

  dispose(): void {
    this.disposed = true;
    this.version++;
    this.key = '';
    this.pending = undefined;
    clearTimeout(this.timer);
    if (!this.busy) {
      this.close();
    }
  }

  private async close(): Promise<void> {
    const file = this.file;
    const generator = this.generator;
    this.file = undefined;
    this.generator = undefined;
    this.cached = undefined;
    try {
      try {
        await generator?.release();
      } finally {
        if (file) {
          await fs.close(file);
        }
      }
    } catch {
      console.warn('Cutleaf: still cleanup failed');
    }
  }
}
