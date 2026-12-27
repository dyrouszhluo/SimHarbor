import { fileIo as fs } from '@kit.CoreFileKit';
import { DEBUG } from 'BuildProfile';

export interface EditorState {
  seq: number;
  durationMs: number;
  positionMs: number;
  speedPercent: number;
  parts: number;
  selected: number;
  square: boolean;
  cropRatioMilli: number;
  mono: boolean;
  filter: string;
  contrast: number;
  saturation: number;
  brightness: number;
  muted: boolean;
  playing: boolean;
  ready: boolean;
  exports: number;
  screen: string;
  tool: string;
  previewPlaying: boolean;
  previewReady: boolean;
  previewPositionMs: number;
}

// A single app-private debug snapshot. No paths, media, error text or commands.
export function publish(filesDir: string, state: EditorState): void {
  if (!DEBUG) {
    return;
  }
  const path = filesDir + '/cutleaf-state.json';
  const temp = path + '.tmp';
  try {
    const json = JSON.stringify(state);
    const file = fs.openSync(temp, fs.OpenMode.WRITE_ONLY | fs.OpenMode.CREATE | fs.OpenMode.TRUNC);
    try {
      if (fs.writeSync(file.fd, json) !== json.length) {
        return;
      }
    } finally {
      fs.closeSync(file);
    }
    fs.renameSync(temp, path);
  } catch {
    console.warn('Cutleaf: debug snapshot unavailable');
  }
}
