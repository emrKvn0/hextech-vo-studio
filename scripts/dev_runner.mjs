import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const rootDir = path.resolve(__dirname, '..');
const webDir = path.join(rootDir, 'lol-matrix-web');
const audioServerPath = path.join(rootDir, 'scripts', 'audio_server.py');
const matrixGeneratorPath = path.join(rootDir, 'scripts', 'generate_matrix_database.py');
const lorGeneratorPath = path.join(rootDir, 'scripts', 'generate_lor_database.py');
const rootMatrixJson = path.join(rootDir, 'lol_matrix_data.json');
const webMatrixJson = path.join(webDir, 'public', 'data', 'lol_matrix_data.json');
const lorFullDbJson = path.join(rootDir, 'cache', 'lor_full_database.json');
const vgmstreamExe = path.join(rootDir, 'vgmstream', 'vgmstream-cli.exe');
const distVgmstreamDir = path.join(rootDir, 'dist', 'LoL_Studio', '_internal', 'vgmstream');
const openFolderUriScript = path.join(rootDir, 'scripts', 'open_folder_uri.py');
const viteBin = path.join(
  webDir,
  'node_modules',
  '.bin',
  process.platform === 'win32' ? 'vite.cmd' : 'vite'
);
const AUDIO_PORT = 8080;

const managedChildren = new Set();
let isShuttingDown = false;

function runNpmSync(args, cwd) {
  if (process.platform === 'win32') {
    return spawnSync('cmd.exe', ['/d', '/s', '/c', 'npm', ...args], {
      cwd,
      stdio: 'inherit',
    });
  }
  return spawnSync('npm', args, { cwd, stdio: 'inherit' });
}

function spawnNpm(args, cwd) {
  if (process.platform === 'win32') {
    return spawn('cmd.exe', ['/d', '/s', '/c', 'npm', ...args], {
      cwd,
      stdio: 'inherit',
    });
  }
  return spawn('npm', args, { cwd, stdio: 'inherit' });
}

function resolvePythonCommand() {
  for (const cmd of ['python', 'py']) {
    const res = spawnSync(cmd, ['--version'], { stdio: 'ignore' });
    if (res.status === 0) {
      return cmd;
    }
  }
  return null;
}

function registerWindowsFolderProtocol(pythonCmd) {
  if (process.platform !== 'win32' || !pythonCmd || !fs.existsSync(openFolderUriScript)) {
    return;
  }
  const pyExeRes = spawnSync(pythonCmd, ['-c', 'import sys, os; p = os.path.join(os.path.dirname(sys.executable), "pythonw.exe"); print(p if os.path.exists(p) else sys.executable)'], {
    encoding: 'utf-8',
  });
  const pywExe = (pyExeRes.stdout || '').trim();
  if (!pywExe) {
    return;
  }
  const baseKey = 'HKCU\\Software\\Classes\\hextech-folder';
  const cmdValue = `"${pywExe}" "${openFolderUriScript}" "%1"`;
  spawnSync('reg', ['add', baseKey, '/ve', '/d', 'URL:Hextech Folder Protocol', '/f'], { stdio: 'ignore' });
  spawnSync('reg', ['add', baseKey, '/v', 'URL Protocol', '/d', '', '/f'], { stdio: 'ignore' });
  spawnSync('reg', ['add', `${baseKey}\\shell\\open\\command`, '/ve', '/d', cmdValue, '/f'], { stdio: 'ignore' });
}

function isPortOpen(port, host = '127.0.0.1', timeoutMs = 300) {
  return new Promise((resolve) => {
    const socket = net.createConnection({ port, host });
    const done = (result) => {
      socket.removeAllListeners();
      socket.destroy();
      resolve(result);
    };
    socket.setTimeout(timeoutMs);
    socket.once('connect', () => done(true));
    socket.once('timeout', () => done(false));
    socket.once('error', () => done(false));
  });
}

function killChildTree(child) {
  if (!child || child.exitCode !== null || child.killed) {
    return;
  }
  if (process.platform === 'win32' && child.pid) {
    spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], {
      stdio: 'ignore',
    });
    return;
  }
  try {
    child.kill('SIGTERM');
  } catch {
    // Process may have already exited.
  }
}

function shutdown(exitCode = 0) {
  if (isShuttingDown) {
    return;
  }
  isShuttingDown = true;
  for (const child of managedChildren) {
    killChildTree(child);
  }
  process.exit(exitCode);
}

process.on('SIGINT', () => shutdown(0));
process.on('SIGTERM', () => shutdown(0));

async function main() {
  if (!fs.existsSync(viteBin)) {
    console.log('📦 lol-matrix-web bağımlılıkları eksik, npm install çalıştırılıyor...');
    const installRes = runNpmSync(['install'], webDir);
    if (installRes.status !== 0) {
      console.error('❌ lol-matrix-web npm install başarısız oldu.');
      process.exit(installRes.status ?? 1);
    }
  }

  const pythonCmd = resolvePythonCommand();
  registerWindowsFolderProtocol(pythonCmd);

  if (!fs.existsSync(webMatrixJson)) {
    fs.mkdirSync(path.dirname(webMatrixJson), { recursive: true });
    if (fs.existsSync(rootMatrixJson)) {
      console.log('📋 lol_matrix_data.json Vite public/data dizinine kopyalanıyor...');
      fs.copyFileSync(rootMatrixJson, webMatrixJson);
    } else if (pythonCmd && fs.existsSync(matrixGeneratorPath)) {
      console.log('🗄️ lol_matrix_data.json bulunamadı, veritabanı otomatik oluşturuluyor...');
      const genRes = spawnSync(pythonCmd, [matrixGeneratorPath], {
        cwd: rootDir,
        stdio: 'inherit',
      });
      if (genRes.status !== 0) {
        console.warn('⚠️ Veritabanı oluşturulamadı; LoL modu yüklenemeyebilir.');
      }
    } else {
      console.warn('⚠️ lol_matrix_data.json bulunamadı ve Python mevcut olmadığı için üretilemedi.');
    }
  }

  if (!fs.existsSync(lorFullDbJson) && pythonCmd && fs.existsSync(lorGeneratorPath)) {
    console.log('🃏 cache/lor_full_database.json bulunamadı, LoR veritabanı oluşturuluyor...');
    const lorRes = spawnSync(pythonCmd, [lorGeneratorPath], {
      cwd: rootDir,
      stdio: 'inherit',
    });
    if (lorRes.status !== 0) {
      console.warn('⚠️ LoR veritabanı oluşturulamadı; LoR sesleri yüklenemeyebilir.');
    }
  }

  if (!fs.existsSync(vgmstreamExe)) {
    if (fs.existsSync(path.join(distVgmstreamDir, 'vgmstream-cli.exe'))) {
      console.log('🔊 vgmstream bulunamadı, dist/_internal/vgmstream içinden kopyalanıyor...');
      fs.cpSync(distVgmstreamDir, path.join(rootDir, 'vgmstream'), { recursive: true });
    } else {
      console.warn('⚠️ vgmstream/vgmstream-cli.exe bulunamadı! Ses oynatma/indirme için README.md içindeki vgmstream kurulumunu yapın.');
    }
  }

  const audioAlreadyRunning = await isPortOpen(AUDIO_PORT);
  if (audioAlreadyRunning) {
    console.log(`ℹ️ Port ${AUDIO_PORT} zaten dinleniyor; mevcut ses sunucusu kullanılacak.`);
  } else {
    if (!pythonCmd) {
      console.warn('⚠️ Python (python/py) bulunamadı; ses sunucusu başlatılamadı, sadece web arayüzü açılıyor.');
    } else {
      console.log('🎧 LoL JIT Ses Sunucusu başlatılıyor (http://127.0.0.1:8080)...');
      const audioChild = spawn(pythonCmd, [audioServerPath], {
        cwd: rootDir,
        stdio: ['ignore', 'inherit', 'inherit'],
      });
      managedChildren.add(audioChild);
      audioChild.on('exit', (code) => {
        managedChildren.delete(audioChild);
        if (!isShuttingDown && code !== 0 && code !== null) {
          console.warn(`⚠️ Ses sunucusu beklenmedik şekilde kapandı (kod: ${code}).`);
        }
      });
    }
  }

  console.log('🚀 LoL Matrix Web (Vite) başlatılıyor (http://localhost:5173)...');
  const extraArgs = process.argv.slice(2);
  const npmArgs = extraArgs.length > 0 ? ['run', 'dev', '--', ...extraArgs] : ['run', 'dev'];
  const webChild = spawnNpm(npmArgs, webDir);
  managedChildren.add(webChild);

  webChild.on('exit', (code) => {
    managedChildren.delete(webChild);
    shutdown(code ?? 0);
  });
}

main().catch((err) => {
  console.error('❌ Başlatma hatası:', err);
  shutdown(1);
});
