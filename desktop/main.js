'use strict';

const { app, BrowserWindow, dialog, ipcMain, Menu, nativeImage, shell } = require('electron');
const { spawn, spawnSync } = require('child_process');
const fs = require('fs');
const http = require('http');
const net = require('net');
const os = require('os');
const path = require('path');

app.setAppUserModelId('com.minhafinanceira.desktop');

// Estabilidade em Windows 10/11 e instalações em discos secundários (D:\, E:\, etc.)
app.commandLine.appendSwitch('no-sandbox');
app.commandLine.appendSwitch('disable-gpu-sandbox');
app.commandLine.appendSwitch('no-proxy-server');
app.commandLine.appendSwitch('proxy-bypass-list', '<-loopback>');
app.commandLine.appendSwitch(
  'disable-features',
  'NetworkServiceSandbox,AudioServiceSandbox,RendererCodeIntegrity'
);

let mainWindow = null;
let pythonProc = null;
let backendPort = 0;
let serverUrl = '';
let isQuitting = false;
let hasFlushedOnQuit = false;

function copyDirFilesIfMissing(srcDir, dstDir) {
  if (!fs.existsSync(srcDir)) return;
  fs.mkdirSync(dstDir, { recursive: true });
  for (const entry of fs.readdirSync(srcDir, { withFileTypes: true })) {
    const s = path.join(srcDir, entry.name);
    const d = path.join(dstDir, entry.name);
    if (entry.isDirectory()) {
      copyDirFilesIfMissing(s, d);
    } else if (entry.isFile() && !fs.existsSync(d)) {
      try { fs.copyFileSync(s, d); } catch (_) {}
    }
  }
}

function resolveUserDataDir() {
  if (process.env.MINHA_FINANCEIRA_DATA_DIR && process.env.MINHA_FINANCEIRA_DATA_DIR.trim()) {
    return path.resolve(process.env.MINHA_FINANCEIRA_DATA_DIR.trim());
  }
  const localApp = process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local');
  const defaultAppData = path.join(localApp, 'MinhaFinanceira');

  // Quando instalado em outro disco (ex.: D:\Minha Financeira App), armazena banco SQLite,
  // uploads, backups locais automáticos e sessão diretamente em <install_dir>\dados
  if (app.isPackaged) {
    try {
      const exeDir = path.dirname(process.execPath);
      const driveRoot = (path.parse(exeDir).root || '').toUpperCase();
      const driveDataDir = path.join(exeDir, 'dados');
      if ((driveRoot && driveRoot !== 'C:\\') || fs.existsSync(driveDataDir)) {
        fs.mkdirSync(driveDataDir, { recursive: true });
        const probe = path.join(driveDataDir, '.write_probe');
        fs.writeFileSync(probe, 'ok');
        fs.unlinkSync(probe);

        const dstDb = path.join(driveDataDir, 'minha_financeira.db');
        const srcDb = path.join(defaultAppData, 'minha_financeira.db');
        if (!fs.existsSync(dstDb) && fs.existsSync(srcDb)) {
          fs.copyFileSync(srcDb, dstDb);
          copyDirFilesIfMissing(path.join(defaultAppData, 'uploads'), path.join(driveDataDir, 'uploads'));
          copyDirFilesIfMissing(path.join(defaultAppData, 'backups_locais'), path.join(driveDataDir, 'backups_locais'));
        }
        return driveDataDir;
      }
    } catch (_) {}
  }
  return defaultAppData;
}

try {
  const initialDataRoot = resolveUserDataDir();
  const customChromiumProfile = path.join(initialDataRoot, 'electron_profile');
  fs.mkdirSync(customChromiumProfile, { recursive: true });
  app.setPath('userData', customChromiumProfile);
} catch (_) {}

function resolveEngineRoot() {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, 'app_engine');
  }
  const cleanStaged = path.join(__dirname, 'app_engine_clean');
  if (fs.existsSync(path.join(cleanStaged, 'desktop_launcher.py'))) {
    return cleanStaged;
  }
  return path.resolve(__dirname, '..');
}

function resolvePythonBin() {
  const bundledPkg = path.join(process.resourcesPath || '', 'python_runtime', 'python.exe');
  const bundledDev = path.join(__dirname, 'portable_runtime', 'python_runtime', 'python.exe');
  const localApp = process.env.LOCALAPPDATA || path.join(os.homedir(), 'AppData', 'Local');
  const candidates = [
    ...(app.isPackaged ? [bundledPkg] : [bundledDev, bundledPkg]),
    path.join(localApp, 'Programs', 'Python', 'Python312', 'python.exe'),
    path.join(localApp, 'Programs', 'Python', 'Python311', 'python.exe'),
    'python',
  ];
  for (const cand of candidates) {
    if (cand && (cand === 'python' || fs.existsSync(cand))) {
      return cand;
    }
  }
  return 'python';
}

function resolveIconPath() {
  const unpacked = __dirname.replace('app.asar', 'app.asar.unpacked');
  const candidates = [
    path.join(unpacked, 'icon.ico'),
    path.join(__dirname, 'icon.ico'),
    path.join(unpacked, 'icon.png'),
    path.join(__dirname, 'icon.png'),
  ];
  for (const p of candidates) {
    if (fs.existsSync(p)) return p;
  }
  return path.join(__dirname, 'icon.ico');
}

function findFreePort(preferredPort = 18520) {
  return new Promise((resolve, reject) => {
    const tryListen = portToTry => {
      const srv = net.createServer();
      srv.unref();
      srv.on('error', () => {
        if (portToTry !== 0) {
          tryListen(0);
        } else {
          reject(new Error('Não foi possível alocar porta local em 127.0.0.1.'));
        }
      });
      srv.listen(portToTry, '127.0.0.1', () => {
        const chosen = srv.address().port;
        srv.close(() => resolve(chosen));
      });
    };
    tryListen(preferredPort);
  });
}

function checkBackendHealth(url) {
  return new Promise(resolve => {
    if (!url) return resolve(false);
    const req = http.get(`${url}/health`, { timeout: 1500 }, res => {
      let body = '';
      res.on('data', chunk => { body += chunk; });
      res.on('end', () => {
        if (res.statusCode !== 200) return resolve(false);
        try {
          const parsed = JSON.parse(body);
          resolve(Boolean(parsed && parsed.status === 'ok' && parsed.sistema === 'Minha Financeira'));
        } catch (_) {
          resolve(false);
        }
      });
    });
    req.on('error', () => resolve(false));
    req.on('timeout', () => {
      req.destroy();
      resolve(false);
    });
  });
}

function flushBackendPersistence(url) {
  return new Promise(resolve => {
    if (!url) return resolve(false);
    try {
      const target = new URL(`${url}/api/cloud/local-flush`);
      const req = http.request(
        {
          hostname: target.hostname,
          port: target.port,
          path: target.pathname,
          method: 'POST',
          timeout: 900,
        },
        res => {
          res.resume();
          res.on('end', () => resolve(res.statusCode === 200));
        }
      );
      req.on('error', () => resolve(false));
      req.on('timeout', () => {
        req.destroy();
        resolve(false);
      });
      req.end();
    } catch (_) {
      resolve(false);
    }
  });
}

function killProcessTree(proc) {
  if (!proc || !proc.pid) return;
  const pid = proc.pid;
  try {
    if (process.platform === 'win32') {
      spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], {
        windowsHide: true,
        stdio: 'ignore',
      });
    } else {
      proc.kill('SIGTERM');
    }
  } catch (_) {
    try { proc.kill(); } catch (__) {}
  }
}

async function startBackend(forceRestart = false) {
  if (forceRestart && pythonProc) {
    await flushBackendPersistence(serverUrl);
    killProcessTree(pythonProc);
    pythonProc = null;
    serverUrl = '';
    await new Promise(r => setTimeout(r, 350));
  }

  if (!forceRestart && serverUrl && (await checkBackendHealth(serverUrl))) {
    return serverUrl;
  }

  const userDataDir = resolveUserDataDir();
  const logDir = path.join(userDataDir, 'logs');
  const tmpDir = path.join(userDataDir, '.tmp');
  fs.mkdirSync(path.join(userDataDir, 'uploads'), { recursive: true });
  fs.mkdirSync(path.join(userDataDir, 'backups_locais'), { recursive: true });
  fs.mkdirSync(logDir, { recursive: true });
  fs.mkdirSync(tmpDir, { recursive: true });

  const engineRoot = resolveEngineRoot();
  const launcherScript = path.join(engineRoot, 'desktop_launcher.py');
  if (!fs.existsSync(launcherScript)) {
    throw new Error(`Motor local da Minha Financeira não encontrado em: ${launcherScript}`);
  }

  const pyBin = resolvePythonBin();
  const pyDir = pyBin !== 'python' ? path.dirname(pyBin) : '';
  const pyScripts = pyDir ? path.join(pyDir, 'Scripts') : '';
  const mergedPath = [pyDir, pyScripts, process.env.PATH || process.env.Path || '']
    .filter(Boolean)
    .join(path.delimiter);

  const preferredPort = Number(process.env.MINHA_FINANCEIRA_PORT) || 18520;
  backendPort = await findFreePort(preferredPort);
  let candidateUrl = `http://127.0.0.1:${backendPort}`;
  const portMarkerPath = path.join(userDataDir, '.backend_port');
  try {
    if (fs.existsSync(portMarkerPath)) fs.unlinkSync(portMarkerPath);
  } catch (_) {}

  const logFd = fs.openSync(path.join(logDir, 'desktop_backend.log'), 'a');
  const env = {
    ...process.env,
    PATH: mergedPath,
    PYTHONPATH: [path.join(engineRoot, 'backend'), engineRoot].join(path.delimiter),
    PYTHONNOUSERSITE: '1',
    PYTHONUTF8: '1',
    PYTHONIOENCODING: 'utf-8',
    PYTHONUNBUFFERED: '1',
    PYTHONDONTWRITEBYTECODE: '1',
    TEMP: tmpDir,
    TMP: tmpDir,
    CLOUD_CONTAINER: '0',
    RENDER: '',
    RENDER_SERVICE_ID: '',
    MINHA_FINANCEIRA_DESKTOP_MODE: '1',
    MINHA_FINANCEIRA_NO_BROWSER: '1',
    MINHA_FINANCEIRA_PORT: String(backendPort),
    MINHA_FINANCEIRA_DATA_DIR: userDataDir,
    MINHA_FINANCEIRA_DB_PATH: path.join(userDataDir, 'minha_financeira.db'),
  };

  pythonProc = spawn(pyBin, ['-X', 'utf8', '-u', launcherScript], {
    cwd: engineRoot,
    windowsHide: true,
    stdio: ['ignore', logFd, logFd],
    env,
  });
  try { fs.closeSync(logFd); } catch (_) {}

  pythonProc.on('exit', () => {
    pythonProc = null;
  });

  const startedAt = Date.now();
  while (Date.now() - startedAt < 40000) {
    try {
      if (fs.existsSync(portMarkerPath)) {
        const announcedPort = Number(fs.readFileSync(portMarkerPath, 'utf8').trim());
        if (announcedPort > 0 && announcedPort !== backendPort) {
          backendPort = announcedPort;
          candidateUrl = `http://127.0.0.1:${backendPort}`;
        }
      }
    } catch (_) {}
    if (await checkBackendHealth(candidateUrl)) {
      serverUrl = candidateUrl;
      try {
        fs.writeFileSync(
          path.join(userDataDir, 'desktop_endpoint.json'),
          JSON.stringify(
            {
              url: serverUrl,
              port: backendPort,
              dataDir: userDataDir,
              dbPath: path.join(userDataDir, 'minha_financeira.db'),
              pid: process.pid,
              py_pid: pythonProc ? pythonProc.pid : null,
            },
            null,
            2
          ),
          'utf8'
        );
      } catch (_) {}
      return serverUrl;
    }
    if (!pythonProc) {
      break;
    }
    await new Promise(r => setTimeout(r, 200));
  }

  let logTail = '';
  try {
    const rawLog = fs.readFileSync(path.join(logDir, 'desktop_backend.log'), 'utf8');
    logTail = rawLog.slice(-900);
  } catch (_) {}
  throw new Error(
    `O motor Python integrado não respondeu a tempo em ${candidateUrl}.\n\nDetalhes:\n${logTail || 'Verifique o log em ' + logDir}`
  );
}

function createMainWindow() {
  const iconPath = resolveIconPath();
  const iconImg = nativeImage.createFromPath(iconPath);

  Menu.setApplicationMenu(null);

  mainWindow = new BrowserWindow({
    width: 1380,
    height: 880,
    minWidth: 980,
    minHeight: 660,
    title: 'Minha Financeira',
    icon: iconImg.isEmpty() ? iconPath : iconImg,
    backgroundColor: '#07080B',
    autoHideMenuBar: true,
    show: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      spellcheck: true,
    },
  });

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (serverUrl && url.startsWith(serverUrl)) {
      return { action: 'allow' };
    }
    if (/^https?:\/\//i.test(url) || /^mailto:/i.test(url)) {
      shell.openExternal(url);
    }
    return { action: 'deny' };
  });

  mainWindow.webContents.on('did-finish-load', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    mainWindow.webContents
      .executeJavaScript(
        `if ('serviceWorker' in navigator) {
          navigator.serviceWorker.getRegistrations().then(rs => rs.forEach(r => r.unregister())).catch(() => {});
        }`
      )
      .catch(() => {});
  });

  mainWindow.on('close', e => {
    if (!hasFlushedOnQuit && pythonProc && serverUrl) {
      e.preventDefault();
      hasFlushedOnQuit = true;
      isQuitting = true;
      flushBackendPersistence(serverUrl).finally(() => {
        killProcessTree(pythonProc);
        pythonProc = null;
        app.quit();
      });
      return;
    }
    isQuitting = true;
    app.quit();
  });
}

function bringToFront() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.show();
  mainWindow.focus();
}

ipcMain.handle('desktop:restart-backend', async () => {
  const url = await startBackend(true);
  if (mainWindow && !mainWindow.isDestroyed()) {
    await mainWindow.loadURL(url);
  }
  return { ok: true, url };
});

ipcMain.handle('desktop:open-data-folder', async () => {
  const dir = resolveUserDataDir();
  fs.mkdirSync(dir, { recursive: true });
  await shell.openPath(dir);
  return { ok: true, path: dir };
});

ipcMain.handle('desktop:get-info', async () => ({
  isDesktopApp: true,
  version: app.getVersion(),
  execPath: process.execPath,
  dataDir: resolveUserDataDir(),
  dbPath: path.join(resolveUserDataDir(), 'minha_financeira.db'),
  serverUrl,
}));

function pruneExportedBackupsDir(dirPath, maxFiles = 20) {
  try {
    const entries = fs
      .readdirSync(dirPath, { withFileTypes: true })
      .filter(e => e.isFile() && e.name.toLowerCase().endsWith('.zip'))
      .map(e => {
        const full = path.join(dirPath, e.name);
        return { full, mtime: fs.statSync(full).mtimeMs };
      })
      .sort((a, b) => a.mtime - b.mtime);
    while (entries.length > maxFiles) {
      const oldest = entries.shift();
      try { fs.unlinkSync(oldest.full); } catch (_) {}
    }
  } catch (_) {}
}

ipcMain.handle('desktop:save-backup-zip', async (_event, payload) => {
  const safeName = path.basename(String(payload?.filename || 'minha_financeira_backup.zip'));
  const rawBytes = Buffer.from(payload?.bytes || []);
  if (!rawBytes.length) {
    throw new Error('Pacote de backup vazio gerado pelo navegador integrado.');
  }
  const userDataDir = resolveUserDataDir();
  const localExportCopyDir = path.join(userDataDir, 'backups_exportados');
  fs.mkdirSync(localExportCopyDir, { recursive: true });

  const autoDir = (process.env.MINHA_FINANCEIRA_AUTO_DOWNLOAD_DIR || '').trim();
  if (autoDir) {
    fs.mkdirSync(autoDir, { recursive: true });
    const dst = path.join(autoDir, safeName);
    fs.writeFileSync(dst, rawBytes);
    try {
      const copyDst = path.join(localExportCopyDir, safeName);
      if (path.resolve(copyDst) !== path.resolve(dst)) {
        fs.writeFileSync(copyDst, rawBytes);
      }
      pruneExportedBackupsDir(localExportCopyDir, 20);
    } catch (_) {}
    return { ok: true, path: dst };
  }

  let downloadsDir = userDataDir;
  try { downloadsDir = app.getPath('downloads'); } catch (_) {}
  const defaultTarget = path.join(downloadsDir, safeName);

  const result = await dialog.showSaveDialog(mainWindow, {
    title: 'Salvar Backup Minha Financeira (.zip)',
    defaultPath: defaultTarget,
    filters: [{ name: 'Pacote de Backup ZIP', extensions: ['zip'] }],
  });

  if (result.canceled || !result.filePath) {
    return { ok: false, canceled: true };
  }
  try {
    fs.writeFileSync(result.filePath, rawBytes);
  } catch (err) {
    throw new Error(`Não foi possível gravar em "${result.filePath}": ${err.message || err}`);
  }
  try {
    const copyDst = path.join(localExportCopyDir, safeName);
    if (path.resolve(copyDst) !== path.resolve(result.filePath)) {
      fs.writeFileSync(copyDst, rawBytes);
    }
    pruneExportedBackupsDir(localExportCopyDir, 20);
  } catch (_) {}
  return { ok: true, path: result.filePath };
});

const singleLock = app.requestSingleInstanceLock();
if (!singleLock) {
  app.quit();
} else {
  app.on('second-instance', () => {
    bringToFront();
  });

  app.whenReady().then(async () => {
    createMainWindow();
    try {
      await mainWindow.loadFile(path.join(__dirname, 'splash.html'));
    } catch (_) {}

    try {
      const url = await startBackend(false);
      if (mainWindow && !mainWindow.isDestroyed()) {
        try {
          await mainWindow.webContents.session.setProxy({ mode: 'direct' });
        } catch (_) {}
        await mainWindow.loadURL(url);
        bringToFront();
      }
    } catch (err) {
      dialog.showErrorBox('Erro ao iniciar Minha Financeira', err.message || String(err));
      app.quit();
    }
  });
}

app.on('before-quit', () => {
  isQuitting = true;
  killProcessTree(pythonProc);
  pythonProc = null;
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin' || isQuitting) {
    app.quit();
  }
});
