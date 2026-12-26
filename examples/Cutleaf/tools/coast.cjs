// Reproducible, all-original moving test footage. Optional Node + @napi-rs/canvas + ffmpeg.
// The distributed MP4 is ready to use. This program never fetches media or overwrites the destination.
const { createCanvas } = require('@napi-rs/canvas')
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const { join } = require('node:path')
const { existsSync, writeFileSync, mkdtempSync, unlinkSync, rmdirSync } = require('node:fs')
const { tmpdir } = require('node:os')
const { sin, cos, PI, abs, round, floor } = Math
const W = 1280,
  H = 720,
  fps = 30,
  len = 8
const canvas = createCanvas(W, H)
const g = canvas.getContext('2d')
let seed = 76345
function rand() {
  seed = (Math.imul(1664525, seed) + 1013904223) >>> 0
  return seed / 4294967296
}
function path(color, pts, stroke = 0) {
  g.beginPath()
  for (let i = 0; i < pts.length; i += 2) g[i ? 'lineTo' : 'moveTo'](pts[i], pts[i + 1])
  if (stroke) {
    g.strokeStyle = color
    g.lineWidth = stroke
    g.stroke()
  } else {
    g.closePath()
    g.fillStyle = color
    g.fill()
  }
}
function ellipse(color, x, y, w, h) {
  g.beginPath()
  g.ellipse(x, y, w, h, 0, 0, 2 * PI)
  g.fillStyle = color
  g.fill()
}
function rect(color, x, y, w, h) {
  g.fillStyle = color
  g.fillRect(x, y, w, h)
}
function gradient(y0, y1, ...colors) {
  const grad = g.createLinearGradient(0, y0, 0, y1)
  colors.forEach((c, i) => grad.addColorStop(i / (colors.length - 1), c))
  return grad
}
const sky = gradient(0, 430, '#20728e', '#67bdcb', '#ffdca5', '#ffa166')
const water = gradient(366, 720, '#7ed9d2', '#2bafbf', '#107b99', '#074762')
const cliffs = gradient(277, 450, '#da7740', '#a64f35', '#633640')
function tree(x, y, k, c = '#103337') {
  path(c, [x - 1, y, x - 1, y - k, x + 1, y - k, x + 1, y])
  for (let i = 0; i < 4; i++) {
    const w = (i + 2) * k * 0.042,
      top = y - k * (1 - i * 0.16)
    path(c, [x, top, x - w, top + k * 0.4, x - w * 0.42, top + k * 0.37, x + w, top + k * 0.4])
  }
}
function sail(x, y, k, t) {
  g.save()
  g.translate(x, y)
  g.rotate(sin(2.5 * t) * 0.037)
  g.scale(k, k)
  for (let i = 0; i < 15; i++) ellipse('#b6f5e475', -i * 8, 3 + sin(i + t * 3) * 2 + i * 0.85, 12 + i, 1.6)
  path('#123849', [-65, -19, 66, -19, 39, 0, -45, 0])
  path('#fe8259', [-65, -17, 65, -17, 57, -11, -56, -11])
  rect('#fff9d8', -17, -28, 32, 9)
  rect('#174450', -5, -154, 3, 134)
  path('#fff7d5', [-9, -151, -71, -35, -9, -35])
  path('#ff9852', [-9, -74, -9, -55, -60, -55, -49, -74])
  path('#f34b25', [2, -134, 2, -35, 58, -35])
  path('#ff8250', [2, -35, 58, -35, 12, -80])
  path('#fd5326', [-5, -153, -23, -149, -5, -141])
  for (let i = 0; i < 11; i++)
    ellipse(i % 2 ? '#ff663a99' : '#fff6c37a', sin(i * 6 + t * 4) * 9, 10 + i * 5, 32 - i * 2, 1.6)
  g.restore()
}
function render(t) {
  seed = 234
  const pan = t * 27
  rect(sky, 0, 0, W, H)
  const sx = 851 - 3 * t,
    sy = 175 + 3 * t
  const haze = g.createRadialGradient(sx, sy, 70, sx, sy, 260)
  haze.addColorStop(0, '#fff2acaa')
  haze.addColorStop(1, '#fff2ac00')
  rect(haze, 0, 0, W, 430)
  ellipse('#fff8ce', sx, sy, 89, 89)
  for (let i = 0; i < 18; i++) {
    let x = rand() * 1700 - 100 - t * (3 + (i % 5)),
      y = 50 + 235 * rand(),
      w = rand() * 100 + 30
    ellipse('#ffefcd8a', x, y, w, 5)
    ellipse('#ffefcd99', x + 17, y - 4, w * 0.5, 6)
    ellipse('#ffefcda8', x + 38, y - 9, w * 0.3, 7)
  }
  for (let layer = 0; layer < 3; layer++) {
    let pts = [-40, 410]
    for (let i = -6; i < 270; i++) {
      const x = i * 6 - pan * (layer * 0.08 + 0.12)
      const y =
        272 +
        layer * 42 +
        44 * sin(i * 0.032 - 0.6 + layer) +
        14 * sin(i * 0.089 + layer) +
        6 * sin(i * 0.24) +
        rand() * 3
      pts.push(x, y)
    }
    pts.push(1420, 410)
    path(['#c99881', '#987880', '#606278'][layer], pts)
  }
  rect(water, 0, 366, W, H - 366)
  for (let i = 0; i < 1000; i++) {
    const f = rand() ** 1.6,
      y = 370 + f * 351
    let x = ((rand() * 1470 + t * (7 + f * 30)) % 1470) - 90
    let w = (0.1 + rand()) * (10 + f * 50)
    const glow = abs(x - sx) < 12 + f * 132 + rand() * 49
    const h = (0.8 + f * 1.8) * (1 + 0.5 * sin(3 * t + 100 * i))
    ellipse(glow ? '#fff1adce' : i % 3 ? '#b8efe552' : '#114d683c', x, y, w, h)
  }
  g.save()
  g.translate(-pan * 0.52, 0)
  path('#405363', [1020, 417, 1157, 335, 1240, 321, 1305, 253, 1560, 211, 1558, 424])
  path('#273d46', [1174, 439, 1240, 372, 1320, 364, 1391, 329, 1556, 320, 1556, 451])
  g.restore()
  g.save()
  g.translate(-pan, 0)
  path(
    cliffs,
    [
      -16, 288, 212, 269, 331, 282, 464, 235, 603, 284, 656, 328, 666, 390, 725, 438, 615, 457, 561, 443, 470,
      465, 412, 443, 334, 463, 276, 505, 230, 509, 126, 534, -10, 522,
    ],
  )
  path(
    '#663d49',
    [
      -5, 312, 83, 363, 211, 327, 294, 391, 354, 316, 431, 303, 407, 425, 345, 456, 312, 451, 363, 476, 174,
      545, -16, 577,
    ],
  )
  path('#9c5139', [448, 313, 458, 442, 482, 464, 530, 441, 559, 426, 517, 333])
  path('#ed9755', [482, 307, 570, 316, 635, 413, 565, 393, 548, 350, 512, 353, 523, 422])
  path(
    '#103f47',
    [
      -16, 284, 124, 224, 208, 274, 317, 258, 396, 235, 461, 228, 534, 238, 612, 272, 666, 327, 596, 311, 551,
      291, 450, 299, 392, 294, 219, 338, 37, 361, -19, 380,
    ],
  )
  path('#68844e', [232, 292, 354, 263, 419, 235, 522, 243, 605, 274, 648, 308, 553, 281, 453, 275, 343, 284])
  path('#ebad57', [278, 296, 349, 268, 428, 256, 507, 248, 490, 256, 358, 282, 316, 301])
  for (let i = 0; i < 56; i++) {
    let x = 140 + rand() * 259
    tree(x, 272 + (395 - x) * 0.15, 22 + rand() * 83, i % 3 ? '#194a42' : '#276052')
  }
  g.save()
  g.translate(488, 248)
  path('#fcf0ca', [-31, 2, 31, 2, 19, -116, -18, -116])
  path('#ffc176', [-31, 2, -3, 2, -2, -116, -18, -116])
  path('#e5532d', [-24, -59, 25, -59, 21, -91, -21, -91])
  rect('#233f46', -32, -123, 64, 8)
  rect('#253647', -19, -153, 39, 31)
  rect('#ffba59', -14, -148, 10, 18)
  rect('#ffed96', 1, -148, 13, 18)
  path('#bb3b2f', [-26, -153, 0, -176, 26, -153])
  rect('#123744', -1, -187, 3, 14)
  rect('#323e43', 3, -28, 13, 28)
  rect('#193843', 4, -49, 7, 11)
  path('#fff0c5', [24, -1, 86, 5, 86, -20, 53, -40, 24, -31])
  path('#dd4530', [16, -22, 92, -13, 56, -49, 30, -46])
  rect('#b5442a', 54, -15, 12, 16)
  g.restore()
  path('#343944', [652, 414, 687, 398, 727, 427, 783, 444, 689, 453, 604, 451])
  path('#243549', [472, 466, 528, 435, 583, 468, 510, 477])
  ellipse('#ffdfa89a', 709, 455, 81, 2)
  g.restore()
  for (let i = 0; i < 6; i++) {
    const x = 980 + i * 68 - 52 * t,
      y = 80 + (i % 3) * 36 + 19 * sin(i * 5 + t * 0.9),
      flap = sin(t * 4 + i) * 9
    g.strokeStyle = '#1e4855'
    g.lineWidth = 2.8
    g.lineCap = 'round'
    g.beginPath()
    g.moveTo(x - 20, y - flap)
    g.quadraticCurveTo(x - 6, y - 5, x, y + 6)
    g.quadraticCurveTo(x + 7, y - 5, x + 18, y - flap)
    g.stroke()
  }
  sail(1005 - t * 8, 419 + sin(t) * 2, 0.31, t)
  sail(482 + 76 * t, 577 + sin(t * 2) * 4, 1.14, t)
  g.save()
  g.translate(-pan * 1.8, 0)
  path('#123540', [-30, 365, 186, 435, 284, 573, 442, 620, 533, 747, -30, 760])
  for (let i = 0; i < 37; i++) {
    let x = rand() * 451
    tree(x, 476 + x * 0.49, 45 + rand() * 169, i % 4 ? '#143e3e' : '#21554b')
  }
  g.restore()
  g.save()
  g.translate(-pan * 1.95, 0)
  path('#0c2e3c', [1144, 730, 1391, 617, 1467, 555, 1683, 489, 1760, 750])
  for (let i = 0; i < 34; i++) {
    let x = 1267 + rand() * 454
    tree(x, 715 - (x - 1267) * 0.33, 40 + rand() * 135, i % 4 ? '#0f373c' : '#143e3e')
  }
  g.restore()
}
async function main() {
  const output = process.argv[2] || join(__dirname, '../Media/Coast.mp4')
  if (existsSync(output)) throw Error('Choose a new output path')
  const dir = mkdtempSync(join(tmpdir(), 'cutleaf-'))
  const sound = join(dir, 'waves.pcm')
  try {
    const audio = Buffer.alloc(48000 * len * 4)
    let wind = 0,
      foam = 0
    for (let i = 0; i < 48000 * len; i++) {
      const t = i / 48000
      const f = 0.5 + 0.35 * sin((2 * PI * t) / 4) + 0.15 * sin((2 * PI * t) / 2)
      wind = wind * 0.991 + 0.009 * (rand() - 0.5)
      foam = foam * 0.74 + 0.26 * (rand() - 0.5)
      const volume = Math.min(1, t * 50, (len - t) * 50) * 26000
      const sea = 0.95 * wind + foam * (0.025 + 0.32 * f * f)
      audio.writeInt16LE(round(sea * volume), i * 4)
      audio.writeInt16LE(round((0.87 * sea + 0.09 * wind) * volume), i * 4 + 2)
    }
    writeFileSync(sound, audio)
    const ff = spawn(
      process.env.FFMPEG || 'ffmpeg',
      [
        '-nostdin',
        '-hide_banner',
        '-loglevel',
        'error',
        '-n',
        '-f',
        'rawvideo',
        '-pix_fmt',
        'rgba',
        '-s',
        '1280x720',
        '-r',
        '30',
        '-i',
        '-',
        '-f',
        's16le',
        '-ar',
        '48000',
        '-ac',
        '2',
        '-i',
        sound,
        '-c:v',
        'libx264',
        '-profile:v',
        'main',
        '-preset',
        'fast',
        '-crf',
        '16',
        '-pix_fmt',
        'yuv420p',
        '-g',
        '30',
        '-bf',
        '0',
        '-c:a',
        'aac',
        '-b:a',
        '128k',
        '-movflags',
        '+faststart',
        output,
      ],
      { stdio: ['pipe', 'inherit', 'inherit'] },
    )
    const closed = once(ff, 'close')
    for (let i = 0; i < fps * len; i++) {
      render(i / fps)
      if (!ff.stdin.write(canvas.data())) await once(ff.stdin, 'drain')
    }
    ff.stdin.end()
    const [code] = await closed
    if (code !== 0) throw Error('FFmpeg exited with ' + code)
  } finally {
    if (existsSync(sound)) unlinkSync(sound)
    rmdirSync(dir)
  }
}
main().catch((e) => {
  console.error(e.message)
  process.exitCode = 1
})
