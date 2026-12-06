'use strict';

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('MinhaFinanceiraDesktop', {
  isDesktopApp: true,
  version: '1.0.0',
  restartBackend: () => ipcRenderer.invoke('desktop:restart-backend'),
  openDataFolder: () => ipcRenderer.invoke('desktop:open-data-folder'),
  getDesktopInfo: () => ipcRenderer.invoke('desktop:get-info'),
  saveBackupZip: (filename, arrayBuffer) =>
    ipcRenderer.invoke('desktop:save-backup-zip', {
      filename,
      bytes: new Uint8Array(arrayBuffer),
    }),
});
