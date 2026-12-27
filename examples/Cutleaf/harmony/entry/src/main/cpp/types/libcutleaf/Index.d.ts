export const render: (fd: number, offset: number, length: number, output: string,
  segments: number[], crop: string, filter: string, brightness: number, muted: boolean,
  contrast: number, saturation: number) => Promise<void>;

export const gradeFrame: (pixels: ArrayBuffer, width: number, height: number, format: string,
  filter: string, brightness: number, contrast: number, saturation: number) => Promise<ArrayBuffer>;
