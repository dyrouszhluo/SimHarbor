// Transport between the UI sampler and taskpool uses plain data only.
/** Window center x/y, width, height in vp, effective opacity, rotation in degrees. */
export interface Observation {
  value: number[];
  goal?: number[];
  visible?: boolean;
}

export interface Header {
  version: number;
  recordingId: string;
  startEpochMs: number;
  targets: string[];
  region?: number[];
}

export interface Sample {
  t: number;
  width: number;
  height: number;
  observations: Observation[];
}

export interface Cursor {
  bytes: number;
  count: number;
  previous: Observation[];
  reason: string;
}

interface Frame {
  i: number;
  t: number;
  full?: boolean;
  nodes?: Record<string, number[]>;
  goals?: Record<string, number[]>;
  remove?: string[];
}

export function validRegion(r: number[]): boolean {
  return Array.isArray(r) && r.length === 4 && r.every((x: number) => Number.isFinite(x) && x >= 0)
    && r[2] > 0 && r[3] > 0 && r[0] + r[2] <= 1 && r[1] + r[3] <= 1;
}

function geometry(v: number[]): boolean {
  return v.length === 6 && v.every((n: number) => Number.isFinite(n) && Math.abs(n) <= 1e7)
    && v[2] >= 0 && v[3] >= 0 && v[4] >= 0 && v[4] <= 1;
}

function same(a?: number[], b?: number[]): boolean {
  return a === b || (a !== undefined && b !== undefined && a.length === b.length && a.every((x: number, i: number) => x === b[i]));
}

function inView(v: number[], sample: Sample, region: number[]): boolean {
  if (!geometry(v) || v[2] <= 0 || v[3] <= 0 || v[4] <= 0 || sample.width <= 0 || sample.height <= 0) return false;
  const left = sample.width * region[0], top = sample.height * region[1];
  return v[0] + v[2] / 2 > left && v[0] - v[2] / 2 < left + sample.width * region[2] &&
    v[1] + v[3] / 2 > top && v[1] - v[3] / 2 < top + sample.height * region[3];
}

function delta(header: Header, cursor: Cursor, sample: Sample): Frame {
  const i = cursor.count;
  const full = i === 0 || (i + 1) % 30 === 0;
  const frame: Frame = { i, t: sample.t };
  const nodes: Record<string, number[]> = {};
  const goals: Record<string, number[]> = {};
  const remove: string[] = [];
  const region = header.region ?? [0, 0, 1, 1];
  for (let j = 0; j < header.targets.length; j++) {
    const id = header.targets[j];
    const old = cursor.previous[j];
    const next = sample.observations[j];
    if (next.visible === false || !inView(next.value, sample, region)) {
      if (old && old.value.length) remove.push(id);
      cursor.previous[j] = { value: [] };
      continue;
    }
    if (next.goal && !geometry(next.goal)) next.goal = undefined;
    if (full || !old || !same(next.value, old.value) || !same(next.goal, old.goal)) {
      nodes[id] = next.value;
      if (next.goal) goals[id] = next.goal;
    }
    cursor.previous[j] = next;
  }
  if (full) frame.full = true;
  if (full || Object.keys(nodes).length) frame.nodes = nodes;
  if (Object.keys(goals).length) frame.goals = goals;
  if (remove.length) frame.remove = remove;
  return frame;
}

// All strings come from fixed literals or validated ASCII identifiers. The
// final suffix is bounded by the longest reason ("background").
export function encode(header: Header, cursor: Cursor, samples: Sample[], reason: string): string {
  let text = cursor.bytes === 0 ? JSON.stringify(header).slice(0, -1) + ',"frames":[' : '';
  for (const sample of samples) {
    const row = (cursor.count ? ',' : '') + JSON.stringify(delta(header, cursor, sample));
    if (cursor.bytes + text.length + row.length + 32 > 2 * 1024 * 1024) {
      reason = 'limit';
      break;
    }
    text += row;
    cursor.count++;
  }
  if (reason) text += '],"reason":"' + reason + '"}';
  cursor.bytes += text.length;
  cursor.reason = reason;
  return text;
}
