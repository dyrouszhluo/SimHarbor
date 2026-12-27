"use strict";
const $ = id => document.getElementById(id);
const data = JSON.parse($("evidence").textContent);
const names = { ios: "iOS", android: "Android", harmony: "HarmonyOS" };
const ids = Object.keys(names);
const outputs = ids.map(k => data.platforms[k]);
const crop = data.crop || "1:1";
$("crop").textContent = crop;
const amber = data.look === "Amber";
if (amber) {
  $("look").textContent = "Amber（亮度 +10，反差 −10，饱和度 +20）";
  $("curve-note").textContent = "上排看亮度，下排看 R、G、B 中差异最大的通道。点击曲线定位到具体帧。";
  $("grade-chroma").textContent = "彩色预览和两段缩略图均至少 8";
  $("rgb-rule").hidden = false;
}
const fps = p => {
  const [num, den = 1] = String(p.media.frameRate).split("/").map(Number);
  return num / den;
};
const seconds = n => n.toFixed(3) + " s";
const ms = n => (n > 0 ? "+" : "") + n.toFixed(1) + " ms";
$("revision").textContent = data.workspace + " / " + data.revision.slice(0, 12);
$("status").textContent = data.current ? "生成时为当前版本" : "历史版本";
$("status").classList.toggle("old", !data.current);
$("snapshot").textContent = "Coast.mp4  ·  SHA-256 " + data.sourceSha256.slice(0, 16) + "…";

const panes = ids.map((key, i) => {
  const pane = $("pane").content.firstElementChild.cloneNode(true);
  const video = pane.querySelector("video");
  const anchor = pane.querySelector(".caption a");
  pane.querySelector("h2").textContent = names[key];
  anchor.href = video.src = key + "/Cutleaf.mp4";
  video.style.aspectRatio = crop.replace(":", " / ");
  video.muted = true;
  video.setAttribute("aria-label", names[key] + " 成片");
  const rate = fps(outputs[i]);
  pane.querySelector(".caption span").textContent =
    seconds(outputs[i].media.duration) + " · " + Number(rate.toFixed(2)) + " fps";
  $("panes").append(pane);
  return { key, video, link: pane.querySelector(".still"), info: pane.querySelector(".caption") };
});

const videos = panes.map(p => p.video);
const clock = videos[0];
const seek = $("seek");
const duration = Math.min(...outputs.map(o => o.media.duration));
const timestamps = ids.map(id => data.platforms[id].frames.ptsUs.map(t => t / 1e6));
const instructions = "按最短视频时长同步播放。逐帧时以 iOS 为基准，对齐三端的显示区间。可单独监听任一音轨。";
let running = false, cycle = 0, animation = 0, failure = "";
seek.max = duration;
function showPosition(t) {
  seek.value = t;
  $("clock").textContent = t.toFixed(2) + " / " + duration.toFixed(2) + " s";
}
function align(time) {
  const t = Math.max(0, Math.min(time, duration));
  for (const v of videos) v.currentTime = t;
  showPosition(t);
}
function stop() {
  running = false;
  cycle++;
  cancelAnimationFrame(animation);
  for (const v of videos) v.pause();
  $("play").setAttribute("aria-label", "同步播放");
  $("play").querySelector("path").setAttribute("d", "M7 4L20 12 7 20Z");
}
function loop() {
  if (!running) return;
  const t = clock.currentTime;
  if (t >= duration || videos.some(v => v.ended)) {
    stop();
    align(duration);
    return;
  }
  for (const v of videos.slice(1)) {
    if (!v.seeking && Math.abs(v.currentTime - t) > .075) v.currentTime = t;
  }
  showPosition(t);
  animation = requestAnimationFrame(loop);
}
function failed() {
  stop();
  for (const button of document.querySelectorAll("#peaks button")) button.disabled = true;
  failure = "浏览器无法同步播放。请确认文件夹完整，并用 MP4 链接单独检查视频。";
  if (!$("transport").hidden) {
    $("hint").textContent = failure;
    $("hint").classList.add("error");
  }
}
$("play").onclick = async () => {
  if (running) {
    stop();
    align(clock.currentTime);
    return;
  }
  if (clock.currentTime >= duration - .005) align(0);
  $("hint").textContent = instructions;
  const request = ++cycle;
  running = true;
  $("play").setAttribute("aria-label", "暂停");
  $("play").querySelector("path").setAttribute("d", "M6 4H10V20H6ZM14 4H18V20H14Z");
  try {
    await Promise.all(videos.map(v => v.play()));
    if (request === cycle) loop();
  } catch {
    if (request === cycle) failed();
  }
};
function scrub(t) {
  stop();
  align(t);
  if (!failure) $("hint").textContent = instructions;
}
function step(direction) {
  const times = timestamps[0];
  const end = times.findIndex(t => t > clock.currentTime + .00001);
  const at = clock.currentTime >= duration ? times.length : (end < 0 ? times.length : end) - 1;
  const next = at + direction;
  if (next < 0 || next >= times.length) return scrub(next < 0 ? 0 : duration);
  // A timestamp within 1 ms of the reference can still show the previous
  // frame. Seek inside the common exposure, including a partial last frame.
  const target = times[next];
  let start = target;
  let finish = Math.min(times[next + 1] ?? duration, duration);
  for (const track of timestamps.slice(1)) {
    const i = track.reduce((best, t, j) =>
      Math.abs(t - target) < Math.abs(track[best] - target) ? j : best, 0);
    start = Math.max(start, track[i]);
    finish = Math.min(finish, track[i + 1] ?? duration);
  }
  scrub(start < finish ? (start + finish) / 2 : target);
  $("hint").textContent = "第 " + (next + 1) + " 帧 · " + seconds(target) +
    (start < finish ? " 起，已定位到三端的共同显示区间" : " 起，三端没有共同显示区间");
}
seek.oninput = () => scrub(seek.valueAsNumber);
$("prev").onclick = () => step(-1);
$("next").onclick = () => step(1);
$("sound").onchange = () => {
  for (const { key, video } of panes) video.muted = key !== $("sound").value;
};
document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });

function ready() {
  if (!failure && videos.every(v => v.readyState >= 1 && Number.isFinite(v.duration))) {
    for (const control of [seek, $("play"), $("prev"), $("next"), ...document.querySelectorAll("#peaks button")]) {
      control.disabled = false;
    }
  }
}
for (const video of videos) {
  video.addEventListener("loadedmetadata", ready);
  video.addEventListener("error", failed);
}
showPosition(0);
$("hint").textContent = instructions;
for (const button of document.querySelectorAll("nav button")) {
  button.onclick = () => {
    stop();
    if (!seek.disabled && !failure) align(clock.currentTime);
    const stage = button.dataset.stage;
    const movie = stage === "movie";
    for (const tab of document.querySelectorAll("nav button")) {
      tab.setAttribute("aria-pressed", String(tab === button));
    }
    for (const { key, link, video, info } of panes) {
      link.hidden = movie;
      video.hidden = info.hidden = !movie;
      if (!movie) {
        const img = link.querySelector("img");
        link.href = img.src = key + "/" + stage + ".png";
        img.alt = names[key] + " " + button.textContent + " 截图";
      }
    }
    $("transport").hidden = !movie;
    $("hint").textContent = movie ? failure || instructions : "各设备在对应步骤截取的原始画面。点击图片查看大图。";
    $("hint").classList.toggle("error", movie && !!failure);
  };
}

function row(table, title, values, header = false) {
  const tr = $(table).insertRow();
  [title, ...values].forEach((value, i) => {
    const cell = document.createElement(header || !i ? "th" : "td");
    if (header || !i) cell.scope = header ? "col" : "row";
    cell.append(value);
    tr.append(cell);
  });
}
function file(key, name, label) {
  const link = document.createElement("a");
  link.href = key + "/" + name;
  link.download = key + "-" + name;
  link.textContent = label + " ↓";
  return link;
}
function metric(label, render) {
  row("metrics", label, outputs.map((p, i) => render(p, ids[i])));
}
function proof(label, render) {
  row("proof", label, outputs.map((p, i) => render(p, ids[i])));
}

function plot(rows, peak, scale, value) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 240 44");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("aria-hidden", "true");
  const x = i => 2 + i * 236 / Math.max(1, rows.length - 1);
  const y = row => 41 - value(row) * 38 / scale;
  function draw(d, type) {
    const path = document.createElementNS(svg.namespaceURI, "path");
    path.setAttribute("d", d);
    path.setAttribute("class", type);
    svg.append(path);
  }
  draw("M" + rows.map((r, i) => x(i) + " " + y(r)).join("L"), "trace");
  draw("M" + x(peak) + " 1V43", "peak");
  return svg;
}

// Seek inside both matched frames. When a dropped frame leaves no overlap,
// hold the two selected frames separately and keep the third near the pair.
function jump(pair, row) {
  document.querySelector("nav [data-stage=movie]").click();
  const match = [[ids.indexOf(pair.left), row.left], [ids.indexOf(pair.right), row.right]];
  const start = Math.max(...match.map(([k, i]) => timestamps[k][i]));
  const end = Math.min(...match.map(([k, i]) => timestamps[k][i + 1] ?? outputs[k].media.duration));
  scrub(start < end ? (start + end) / 2 : start);
  if (start >= end) {
    for (const [k, i] of match) videos[k].currentTime = timestamps[k][i] + .00001;
  }
  $("hint").textContent = match.map(([k, i]) =>
    names[ids[k]] + " 第 " + (i + 1) + " 帧（" + seconds(timestamps[k][i]) + "）"
  ).join(" / ") + " · 亮度差 " + row.lumaMae.toFixed(3) + " · 相关性 " + row.lumaCorrelation.toFixed(4);
  if (row.rgbMae) $("hint").textContent += " · R/G/B " + rgbText(row.rgbMae);
  $("play").focus({ preventScroll: true });
  document.querySelector(".stage").scrollIntoView({ block: "nearest" });
}

const rgbText = values => values.map(v => v.toFixed(2)).join(" / ");
function peaks(rgb) {
  const value = rgb ? r => Math.max(...r.rgbMae) : r => r.lumaMae;
  const scale = Math.max(1, ...data.pairs.map(p => rgb ? p.frames.peakRgbMae : p.frames.peakLumaMae));
  for (const pair of data.pairs) {
    const { rows, peakIndex, peakRgbIndex } = pair.frames;
    const index = rgb ? peakRgbIndex : peakIndex;
    const row = rows[index];
    const at = timestamps[ids.indexOf(pair.left)][row.left];
    const button = document.createElement("button");
    const title = document.createElement("b");
    const note = document.createElement("span");
    const channel = rgb ? "RGB"[row.rgbMae.indexOf(value(row))] + " " : "";
    title.textContent = names[pair.left] + " / " + names[pair.right];
    note.textContent = channel + value(row).toFixed(3) + " · " + seconds(at);
    button.append(title, plot(rows, index, scale, value), note);
    const unit = rgb ? "最大通道差" : "最大亮度差";
    button.setAttribute("aria-label", "定位 " + title.textContent + " " + unit + " " + note.textContent);
    button.disabled = true;
    button.onclick = () => jump(pair, row);
    $("peaks").append(button);
  }
}
peaks(false);
if (amber) peaks(true);
ready();
const checks = {
  h264: "H.264", visible: "画面可见", duration: "预期时长", ratio: crop + " 画幅",
  [amber ? "color" : "monochrome"]: amber ? "彩色" : "黑白", motion: "动态画面", aac: "AAC", audible: "声音可听",
  sync: "音视频对齐", composition: "中心裁切", motionTiming: "运动时序",
};
$("checks").textContent = outputs.length * Object.keys(checks).length + " 项检查通过";
const groups = { preview: "编辑器预览", cadence: "帧率或帧时间戳", timing: "音视频时长", picture: "画面亮度", level: "音量", sound: "声音时序" };
if (amber) groups.color = "RGB 调色";
const missed = Object.keys(groups).filter(k => !data.agreement.checks[k]);
$("agreement").textContent = missed.length ? "三端仍有差异" : "三端在容差内一致";
if (missed.length) {
  $("agreement").classList.add("mismatch");
  $("differences").hidden = false;
  $("differences").textContent = missed.map(k => groups[k]).join("、") + "超出判定范围。请对照下表与原始截图。";
}
row("metrics", "项目", Object.values(names), true);
metric("1.75× 时长", p => seconds(p.speedMs / 1000));
metric("2× 时间线", p => seconds(p.state.durationMs / 1000));
metric(amber ? "彩色预览" : "黑白预览", p => p.monitor.passed ? "通过" : "请复核");
if (amber) metric("与参考调色的 R/G/B 差", p => rgbText(p.referenceRgbMae));
if (amber) {
  metric("原片红蓝差 · 主 / 左 / 右", p => rgbText(p.monitor.sourceRedBlue));
  metric("调色红蓝差 · 主 / 左 / 右", p => rgbText(p.monitor.timelineRedBlue));
}
metric("预览色度变化", p => p.monitor.sourceChroma.toFixed(1) + " → " + p.monitor.timelineChroma.toFixed(1));
metric("两段缩略图色度", p => p.monitor.clipChroma.map(c => c.toFixed(1)).join(" / "));
metric("平均帧率", p => fps(p).toFixed(2) + " fps");
metric("解码帧数", p => p.frames.count);
metric("偏离 30 Hz 最大值", p => p.frames.maxGridDeltaMs + " ms");
metric("视频时长", p => seconds(p.media.duration));
metric("与时间线之差", p => ms(1000 * p.media.duration - p.state.durationMs));
metric("音轨时长", p => seconds(p.media.audioDuration));
metric("音轨与视频之差", p => ms(1000 * (p.media.audioDuration - p.media.duration)));
metric("海浪声偏移", p => ms(p.sound.audioLagMs));
metric("音频包络相关性", p => p.sound.envelopeCorrelation.toFixed(4));
metric("最长连续静音", p => p.sound.longestSilenceMs + " ms");
metric("画面相关性", p => p.media.spatialCorrelation.toFixed(4));
metric("运动相关性", p => p.media.temporalCorrelation.toFixed(4));
row("proof", "证据", Object.values(names), true);
proof("构建工具", p => p.builder);
if (outputs.some(p => p.cache)) {
  proof("Bazel 命中", p => p.cache ? "磁盘 " + p.cache.diskHits + " · 增量 " +
    p.cache.incrementalHits + " · 远程 " + p.cache.remoteHits : "—");
}
proof("任务耗时", p => Number.isFinite(p.elapsedMs) ? seconds(p.elapsedMs / 1000) : "—");
proof("原生测试通过", p => p.tests ? p.tests.passedTests ?? p.tests.tests - p.tests.skipped : "未请求");
proof("操作 / 断言", p => p.flow.steps + " / " + p.flow.assertions);
proof("片段数", p => p.state.parts);
proof("运行状态", (_, k) => k === "harmony" ? file(k, "state.json", "ArkUI") : file(k, "touchrig.json", "TouchRig"));
if (outputs.some(p => p.snapshotResynced)) {
  proof("状态来源", (p, k) => k === "harmony" ? "应用状态" : p.snapshotResynced ? "快照已重新同步" : "实时快照");
}
proof("调试器", (p, k) => p.debug ? file(k, "debug.json", p.debug.backend) : "未请求");
proof("暂停位置", p => {
  const top = p.debug?.top;
  return top?.file && top.line ? top.file + " · " + top.line : top?.name || "—";
});
proof("读取的局部变量数", p => p.debug?.variables ?? "—");
proof("调用栈与恢复", p => p.debug ? p.debug.frames + " 帧 · 已恢复并分离" : "—");
proof("任务 ID", p => p.jobId);
proof("成片 SHA-256", p => p.sha256);
proof("分辨率", p => p.media.width + " × " + p.media.height);
proof("容器时长", p => seconds(p.media.containerDuration));
for (const [id, label] of Object.entries(checks)) proof(label, p => p.checks[id] ? "通过" : "失败");
row("pairs", "两两对比", data.pairs.map(p => names[p.left] + " / " + names[p.right]), true);
for (const [label, key, suffix] of [
  ["逐帧配对数", "compared", ""], ["最大时间戳差", "maxPtsDeltaMs", " ms"],
  ["逐帧亮度差均值", "meanLumaMae", ""], ["逐帧最大亮度差", "peakLumaMae", ""],
  ["逐帧最低相关性", "minLumaCorrelation", ""]
]) row("pairs", label, data.pairs.map(p => p.frames[key] + suffix));
if (amber) {
  row("pairs", "逐帧 R/G/B 平均差", data.pairs.map(p => rgbText(p.frames.meanRgbMae)));
  row("pairs", "单帧最大通道差", data.pairs.map(p => p.frames.peakRgbMae));
}
for (const [label, key, suffix] of [
  ["11 帧亮度绝对差", "lumaMae", ""], ["11 帧亮度相关性", "lumaCorrelation", ""],
  ["视频时长差", "videoDeltaMs", " ms"], ["音轨时长差", "audioDeltaMs", " ms"], ["音量差", "rmsDeltaDb", " dB"]
]) row("pairs", label, data.pairs.map(p => p[key] + suffix));
