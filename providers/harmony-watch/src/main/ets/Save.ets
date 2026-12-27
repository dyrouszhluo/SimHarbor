import { fileIo as fs } from '@kit.CoreFileKit';
import { taskpool } from '@kit.ArkTS';
import { Cursor, Header, Sample, encode } from './Trace';

@Concurrent
function append(path: string, header: Header, cursor: Cursor, batch: Sample[], reason: string): Cursor {
  const temp = path + '.tmp';
  const flags = cursor.bytes === 0 ? fs.OpenMode.CREATE | fs.OpenMode.TRUNC : fs.OpenMode.APPEND;
  try {
    const text = encode(header, cursor, batch, reason);
    const file = fs.openSync(temp, fs.OpenMode.WRITE_ONLY | flags);
    try {
      if (fs.writeSync(file.fd, text) !== text.length) throw new Error('Incomplete trace');
    } finally {
      fs.closeSync(file);
    }
    if (cursor.reason) fs.renameSync(temp, path);
    return cursor;
  } catch (error) {
    try {
      fs.unlinkSync(temp);
    } catch {
      // Creating the temporary file itself may have failed.
    }
    throw new Error('Watch write failed');
  }
}

export async function save(path: string, header: Header, cursor: Cursor, batch: Sample[], reason: string): Promise<Cursor> {
  return await taskpool.execute(append, path, header, cursor, batch, reason) as Cursor;
}
