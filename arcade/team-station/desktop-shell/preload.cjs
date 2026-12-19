const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('arcade',Object.freeze({
  call:(action,args={})=>ipcRenderer.invoke('action',action,args),
  pick:kind=>ipcRenderer.invoke('pick',kind),
  chat:()=>ipcRenderer.invoke('chat'),
  clear:()=>ipcRenderer.invoke('clear'),
  link:kind=>ipcRenderer.invoke('link',kind),
  onMenu:callback=>ipcRenderer.on('menu-command',(_event,id)=>callback(id)),
  disconnect:()=>ipcRenderer.invoke('disconnect')
}));
