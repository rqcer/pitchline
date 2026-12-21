// Bridge between the Pitchline UI and the desktop shell (no Node access in the page).
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('pitchlineDesktop', {
  openExternal: (url) => ipcRenderer.invoke('open-external', url),
  chooseFolder: () => ipcRenderer.invoke('choose-folder'),
  chooseFiles: () => ipcRenderer.invoke('choose-files'),
  retry: () => ipcRenderer.invoke('retry'),
  showLogs: () => ipcRenderer.invoke('show-logs'),
  onSetup: (cb) => ipcRenderer.on('setup', (_e, state) => cb(state)),
  onAddPaths: (cb) => ipcRenderer.on('add-paths', (_e, paths) => cb(paths)),
});
