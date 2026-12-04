import { randomUUID } from 'node:crypto';
import { readFile, rename, rm, stat, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';

const [apiDirectory] = process.argv.slice(2);
if (!apiDirectory) throw new Error('请指定已安装的 EasyEDA API 目录');
const path = join(resolve(apiDirectory), 'scripts', 'bridge-server.mjs');
const source = await readFile(path, 'utf8');
const start = source.indexOf("req.url === '/eda-windows/select'");
const end = source.indexOf("req.url === '/execute'", start);
if (start < 0 || end < start) throw new Error('未识别该版本的窗口选择接口');
const route = source.slice(start, end);
const oldReply = 'JSON.stringify({ success: true, activeWindowId })';
const newReply = 'JSON.stringify({ success: true, activeWindowId: activeEdaWindowId })';
if (!route.includes('activeEdaWindowId = windowId;')) {
  throw new Error('该版本的窗口状态实现不同，需要核对源文件');
}
if (route.includes(newReply) && !route.includes(oldReply)) {
  console.log('窗口选择接口已修复');
} else {
  if (route.split(oldReply).length !== 2) throw new Error('未识别该版本的响应格式');
  const replacement = source.slice(0, start) + route.replace(oldReply, newReply) + source.slice(end);
  const temporary = path + '.' + randomUUID() + '.tmp';
  try {
    await writeFile(temporary, replacement, { flag: 'wx', mode: (await stat(path)).mode });
    await rename(temporary, path);
  } finally {
    await rm(temporary, { force: true });
  }
  console.log('已修复窗口选择响应 ' + path);
}
