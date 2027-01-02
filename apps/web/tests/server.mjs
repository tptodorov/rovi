// Serves the page assets only; the relay is faked in the browser (tests/page.test.mjs).
import http from 'node:http';
import { readFile } from 'node:fs/promises';
import { extname } from 'node:path';

const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css' };
http.createServer(async (req, res) => {
  const name = new URL(req.url, 'http://x').pathname.slice(1) || 'index.html';
  if (!/^[a-z-]+\.(html|js|css)$/.test(name)) { res.writeHead(404); res.end(); return; }
  try {
    res.setHeader('Content-Type', types[extname(name)]);
    res.end(await readFile(new URL(`../${name}`, import.meta.url)));
  } catch { res.writeHead(404); res.end(); }
}).listen(8178, '127.0.0.1');
